# Hermes implementation plan (proposal, nothing applied)

Basis: `docs/hermes-audit.md`. Sizes: S < 0.5 day, M ~1 day, L 2-3 days of work. **[A]** = needs explicit PO approval before it touches production. Everything not marked [A] is repo-only (branch, PR, CI, local tests) and changes nothing live until merged and deployed; **merging to `setup/hermes-routing` deploys to production** (Railway watches it, CI is not a gate), so every merge that changes runtime behaviour is itself an [A] step.

## Design decisions the audit supports

- Hermes cron already gives a fresh session per run (`cron_<job>_<ts>`) and no memory. The spec's "stateless execution" is mostly configuration, not new code.
- "No LLM" steps (weather fetch, validation, task updates) fit the cron `script` / `no_agent` mechanism: Python in `/data/.hermes/scripts/`, run on schedule, secrets stripped from its env, empty stdout = silent. The LLM only formats or interprets what the script produced.
- Operational state lives in SQLite on `/data` next to Hermes' own `state.db` (no Postgres exists; adding one costs money and a new secret). Hermes memory stays small and gated.
- Config changes go through the overlay. Because the merge never deletes keys, every rollback must set the old value explicitly, not just delete the line.

## Phase 1: model config and OpenRouter (P0), size M

Repo changes (files):
- `hermes-overlay.yaml`: add `model_aliases` `default`/`light`/`reasoning` with placeholder ids (so names are not hardcoded in prompts or jobs); keep `model` = Haiku; add `agent.api_max_retries: 2`, provider request timeout 60 s (confirm key in example config first); **`fallback_providers: []`** to disable the Sonnet failover. `require_approval` is not supported by Hermes; "disabled" is the only safe equivalent. Delegation to Sonnet stays only if the PO wants it; otherwise point `delegation` at Haiku.
- `scripts/check.py`: assert no fallback to a different provider/model without a flag; assert the aliases exist.
- `docs/openrouter-integration.md`, `docs/operations-runbook.md` (rollback commands).
- Stage A (baseline): read-only query of `state.db` sessions grouped by model and by `cron_<job>_` prefix. Needs read access to the volume or the dashboard usage page [A for access method].
- Stage B (test): one throw-away cron job with `provider: openrouter` and a cheap model, run manually, compare to Haiku on tool calls, latency, cost, error handling. [A]: add `OPENROUTER_API_KEY` variable (paid service), create the job.
- Stage C (migration): switch `model.provider/default` per job first, global only after Stage B passes. [A]
Risks: model id typos (check `cost_status` and a manual run before enabling); OpenRouter routes to varying upstream providers (set `provider_routing` to pin or allow only chosen ones); sending personal data to a third party (keep prompts free of private data, review per job).
Rollback: set `model.provider: anthropic`, `default: claude-haiku-5-5` and per-job overrides back, redeploy (merge-config writes `config.yaml.bak` each change). Keep `ANTHROPIC_API_KEY` in place throughout.

## Phase 2: memory and session policy (P0), size M

- `hermes-overlay.yaml`: `session_reset: {mode: idle, idle_minutes: ...}` or `daily` for Telegram; `sessions: {auto_archive: true, auto_prune: true, retention_days: 30}` (transcripts only); `compression` threshold tuned; optionally `memory` char limits unchanged (already small); keep `write_approval`.
- `skills/personal/daily-briefing/SKILL.md`: remove "from memory" reliance and `attach_to_session: true` (cron has no memory; mirroring grows the chat context). Replace with explicit data from the task DB (Phase 4).
- New skill or prompt rule `skills/personal/memory-policy`: what may be stored (preferences, locations, routines, stable decisions, constraints) and what may not (forecasts, status messages, shopping reminders).
- `docs/memory-strategy.md`, `docs/session-management.md`.
Risks: idle/daily reset interrupts a running conversation (notify is on by default); pruning is irreversible for transcripts, but never touches memory, `jobs.json` or the task DB. Rollback: set `session_reset.mode: none` and `sessions.auto_prune: false` explicitly. [A] for turning on prune (deletes data) and for changing the live chat reset behaviour.

## Phase 3: weather (P0), size M

- `scripts/weather/` (stdlib Python, copied into the image to `/data/.hermes/scripts` at boot by the entrypoint, or read from `/usr/local/share`): Open-Meteo adapter (Freiburg 47.999/7.842, Feldberg 47.873/8.003, `Europe/Berlin`, hourly fields from the spec), DWD adapter (Open-Meteo `dwd-icon` model is the same provider; a truly independent DWD source such as Brightsky needs to be chosen and verified, **open item**), validation module with statuses VALID/PARTIAL/CONFLICTING/UNAVAILABLE/STALE and ratings.
- `tests/weather/` with recorded fixtures: both sources, one, none, stale, missing hourly values, conflicting values, DST days (2026-03-29, 2026-10-25).
- Output as JSON on stdout for the cron job; no LLM involved in fetching or rating.
Risks: free-API terms (Open-Meteo non-commercial limits are fine for personal use); outbound network from Railway is open. Rollback: disable the new job; old behaviour (Tavily search in the briefing) stays until Phase 5. Size L if a second independent source needs evaluation.

## Phase 4: task store (P0), size M

- `scripts/tasks/tasks.py` (SQLite, `/data/tasks/tasks.db`, WAL, `BEGIN IMMEDIATE`, unique key on dedupe key, `status` pending/in_progress/completed/dismissed, `completion_history`, `audit_log`, recurring tasks as new instances, postponement). Seed the three known reminders without assuming status for the winter jacket (needs clarification).
- A Hermes skill `skills/personal/task-store` exposing CLI commands the agent calls via the terminal tool (`tasks.py add|complete|postpone|list`), so the chat and cron both use the same state.
- `tests/tasks/` (create, complete, packing vs purchase, duplicates, recurrence, two concurrent writers, restart). `docs/task-management.md`.
Risks: the volume is the only copy: needs a backup/export job (size S, `no_agent` cron writing a dated copy on the same volume is not a real backup, so [A] decision on Railway backups or off-volume export). Rollback: stop using the skill; the DB file is inert. Creating the DB on production is a data change: [A].

## Phase 5: cron redesign (P1), size M

- New jobs created beside the existing ones (old IDs untouched until the new ones pass): `daily-briefing-v2` (script collects weather + tasks, agent on the `light` alias formats, `enabled_toolsets` minimal, `context_from` not used) and `weekend-weather` (Thursday, Fri-Sun Freiburg + Feldberg + MTB assessment). Both deliver to Telegram, no `attach_to_session`.
- Lower `agent.max_turns` for cron (e.g. 20) and set `HERMES_CRON_TIMEOUT` as a variable. Job definitions are runtime data in `/data/.hermes/cron/jobs.json`, so they cannot come from git; ship a `scripts/cron/jobs.yaml` + idempotent installer run by hand. [A] for creating, pausing or removing any production job.
Rollback: pause the v2 jobs, resume the old ones.

## Phase 6: monitoring (P1), size S-M

- Hermes already records tokens, model and cost per session. Add `scripts/monitoring/report.py` (read-only SQL on `state.db`) grouping by job id prefix and model, plus an execution table written by the scripts (job id, session id, sources, data quality, status SUCCESS/PARTIAL_SUCCESS/FAILED/SKIPPED, retries). A weekly `no_agent` cron prints the report. No LLM call for monitoring. `docs/monitoring.md`.
- Check first whether `cost_status` is "unknown" for the Haiku/Sonnet 5.5 ids; if yes, rely on OpenRouter actual cost after Phase 1 and a small local price table for Anthropic.

## Phase 7: tests and runbook (P1), size M

- `tests/` layout as in the spec, run in CI next to `scripts/check.py` (extend `.github/workflows/check.yml`). Provider tests that need real keys stay manual (documented), mocked tests run in CI. `docs/test-report.md`, `docs/operations-runbook.md`, `docs/architecture.md`.
- Optional but recommended: set `checkSuites: true` in Railway so a red CI blocks the deploy. [A]

## Independent small hardening (propose separately, all [A])

Remove the password echo in `docker-entrypoint.sh`; confirm Telegram allowlist; lower `agent.max_turns`; set a spend limit on the Anthropic key; consider Railway backups for the volume.

## PO decisions needed

1. Disable the Haiku to Sonnet fallback now (`fallback_providers: []`)? Delegation to Sonnet stays or goes?
2. Task store: SQLite on `/data` (recommended) or a new Railway Postgres (paid)? Backup approach for the volume.
3. Second weather source: which independent DWD-based service is acceptable?
4. OpenRouter account and key, monthly budget, which models for default/light/reasoning.
5. Session policy: idle or daily reset for the Telegram chat, and prune retention.
6. Permission for read access to `state.db`/`jobs.json` (shell or dashboard) to finish the Stage A baseline.
7. Accept that merging to `setup/hermes-routing` deploys, or enable CI gating first.
