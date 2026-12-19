# Hermes Phase 0 audit

Date: 2026-12-11. Scope: read-only. Nothing in production was changed. No secret values were read, printed or stored (variable names only).
Evidence tags: **[repo]** file in this repo, **[src]** Hermes source at tag `v2026.8.3` (public, `NousResearch/hermes-agent`), **[live]** read-only request to the live service or Railway read APIs, **[unverified]** could not be verified.

## 1. Runtime and version

| Item | Finding | Evidence |
|---|---|---|
| Hermes version | 0.20.0, release 2026.8.3, config_version 33 | [live] `GET /api/status`; [src] `hermes_cli/__init__.py`; [repo] `Dockerfile` pins `nousresearch/hermes-agent:v2026.8.3@sha256:16788311...` |
| Runtime | Single Railway service `hermes-agent`, 1 replica, region europe-west4, `gateway run` plus dashboard on one port (8080) | [live] Railway describe-service; [repo] `Dockerfile`, `docker-entrypoint.sh`, `railway.toml` |
| Gateway | Running; only platform is Telegram (connected) | [live] `/api/status` |
| Deploy source | Branch `setup/hermes-routing` of `avtr108/remote_project`. Latest deployment 2026-11-10 03:28 UTC = merge of PR #2, so HEAD is what runs | [live] describe-service, `git log` |
| Build | `railway.toml` says DOCKERFILE; the service config shows builder `RAILPACK`. The file-based config normally wins, **[unverified]** which one built the running image (the pinned image behaviour suggests Dockerfile) | [live], [repo] |
| `checkSuites: false` | Railway does not wait for GitHub CI before deploying: a merged PR deploys even if `check` is red | [live] |

## 2. Model configuration

- Overlay (`hermes-overlay.yaml`) sets `model.provider: anthropic`, `model.default: claude-haiku-5-5`. Delegated subagents: `delegation.model: claude-sonnet-5-5`. Aliases `/model sonnet|haiku` are session-only.
- Exact Haiku identifier in use: `claude-haiku-5-5`. It matches the model ID list given to this tooling; whether the live Anthropic API accepts it right now is **[unverified]** (would need a paid call; not made).
- **Fallback is enabled and goes to a more expensive model:** `fallback_providers: [anthropic / claude-sonnet-5-5]`. `fallback_providers` is a real key in this version [src `agent/agent_init.py`, `gateway/run.py` get_fallback_chain]. This conflicts with the spec ("fallback disabled", "never silently switch to more expensive models"). Sonnet is also used automatically for delegation.
- Config is merged on every boot by `merge-config.py` into `/data/.hermes/config.yaml`. **The merge only adds or overrides keys; removing a key from the overlay does not remove it from the live config** (dicts merged, lists replaced) [repo `merge-config.py`]. To disable something it must be set explicitly, e.g. `fallback_providers: []`. This matters for every rollback.
- The live `config.yaml` itself could not be read: **[unverified]** (no shell/dashboard access used). Keys not in the overlay therefore run at Hermes defaults (below).

## 3. Cron jobs

| Question | Finding | Evidence |
|---|---|---|
| Where defined/stored | `<HERMES_HOME>/cron/jobs.json` = `/data/.hermes/cron/jobs.json` (on the volume), outputs in `cron/output/<job_id>/`, cross-process lock `.jobs.lock` | [src] `cron/jobs.py` |
| Existing jobs | Which jobs exist is **[unverified]**: reading `jobs.json` needs shell/dashboard access. The repo only ships the skill that creates `daily-briefing` on request | [repo] `skills/personal/daily-briefing` |
| Job fields | prompt, schedule, skills, **model, provider, base_url (per job)**, script, `no_agent`, `context_from`, `enabled_toolsets`, `workdir`, `deliver`, `attach_to_session`, repeat | [src] `cron/jobs.py create_job` |
| Session per run | **Every run is a fresh agent session**, id `cron_<job_id>_<YYYYmmdd_HHMMSS>`, `platform="cron"`, `skip_context_files` unless workdir set | [src] `cron/scheduler.py` (~L3015, ~L3490-3520) |
| Memory in cron | **`skip_memory=True`: cron runs do not load or write built-in memory.** The `daily-briefing` skill says "from memory", which a cron run cannot see (it only sees what is in its prompt, skills and tool results) | [src] `cron/scheduler.py` L3517 |
| Mirroring | Skill creates the job with `attach_to_session: true`, so each briefing is also appended to the Telegram chat session transcript. This feeds the long-lived chat context and works against "fresh, isolated sessions" | [repo] skill; [src] `_cron_mirror_delivery_enabled` |
| Chaining/handoff | `context_from: <job_id>` injects only the last output of another job. Small structured handoff is supported | [src] |
| No-LLM jobs | `no_agent: true` + `script` runs a script on schedule and delivers its stdout, no model call; empty stdout = silent. A pre-run `script` can also feed data into an agent job and a wake-gate can skip the agent. Scripts live in `HERMES_HOME/scripts/` and run with Hermes secrets stripped from the environment | [src] `cron/scheduler.py` `_run_job_script`, `_parse_wake_gate` |
| Limits | Inactivity timeout 600 s (`HERMES_CRON_TIMEOUT`, 0 = unlimited); `agent.max_turns` default **500**, also applied to cron | [src] |
| Overlap/idempotency | Advisory file lock on `jobs.json`, one-shot run claims. No built-in idempotency for the *effects* of a job | [src] |

## 4. Memory, sessions, context

- **Built-in memory:** two small stores, `MEMORY.md` (default limit 2200 chars) and `USER.md` (1375 chars); nudge every 10 turns, flush before context loss if >=6 turns. The agent must consolidate when full. This is a hard size cap, not "compaction" of old data. Overlay sets only `memory.write_approval: true`. [src `cli-config.yaml.example`, `tools/memory_tool.py`, `tools/write_approval.py`]
- **Approval:** with `write_approval`, gateway and background-review writes are staged in `/data/.hermes/pending/memory/` and reviewed with `/memory pending`, `/memory approve|reject`. Works as the repo describes. [src]
- **Chat sessions (Telegram):** `session_reset.mode` default is **`none`**: the Telegram chat is one session that grows until compression. Overlay does not set it. [src `gateway/config.py` SessionResetPolicy]. Supported modes: `daily`, `idle`, `both`, `none`, per platform/type; on reset the agent first flushes memory.
- **Context management:** automatic compression is on by default; threshold 0.50 of the window, floored at 0.75 for models under 512K, per-model thresholds and an absolute `threshold_tokens` cap are supported; an auxiliary model summarises. Optional deterministic tool-result pruning (`proactive_prune_tokens`, off). [src `agent/context_compressor.py`, example config]. Context window of `claude-haiku-5-5`: **[unverified]** (not found in the static tables; resolved at runtime).
- **Cleanup/expiry:** `sessions.auto_prune` (default **false**, retention 90 d, VACUUM) and `sessions.auto_archive` (default false, 3 d) exist, run at gateway start. Pruning deletes session transcripts only; memory files, `jobs.json` and cron output are separate. [src `gateway/run.py` ~L6050, `hermes_state.py`]
- **Session storage:** SQLite `state.db` in `HERMES_HOME` (WAL, auto fallback to DELETE on unsafe filesystems; `database.journal_mode`). [src]

## 5. Tokens and cost

- `state.db` `sessions` stores per-session token counts, `estimated_cost_usd`, `actual_cost_usd`, `cost_status`, `cost_source`, model and billing provider. `InsightsEngine` (`agent/insights.py`) and the `/usage` and insights commands aggregate them. Because cron session ids start with `cron_<job_id>_`, per-job cost is a plain SQL grouping. [src `hermes_state.py`, `agent/usage_pricing.py`]
- OpenRouter has a dedicated billing route (`official_models_api`, live model pricing) [src]. For Anthropic direct, cost is estimated from a static table; I found no `claude-haiku-5-5` / `claude-sonnet-5-5` entry in `usage_pricing.py`, so current cost for these may show as unknown. **[unverified]**, check `cost_status` in the live DB.
- Existing consumption data: **[unverified]** (not read; it lives in `/data/.hermes/state.db`). Stage A baseline needs read access to it or the dashboard usage page.

## 6. Tools and skills

- Tools: Hermes default toolsets; web via Tavily (`web.backend: tavily`, key `TAVILY_API_KEY` present) [repo overlay, [live] var names]. Cron `enabled_toolsets` can restrict tools per job to cut prompt size [src].
- Skills loaded from `/usr/local/share/hermes-skills` (`skills.external_dirs`), copied from `skills/` at build: `onboarding-interview`, `daily-briefing`, `remembro-helper` [repo]. Remembro helper is a static snapshot (2026-11-09) with an idea inbox file `/data/.hermes/profile/remembro-inbox.md`.
- Memory approval (PR #1) and Tavily (PR #1): configured in overlay, behaviour verified in source above; that they are active in the live process **[unverified]** beyond the matching deploy time.
- CI (PR #2): `scripts/check.py` ran green here (overlay valid and secret-free, merge script first-boot/merge/idempotent/backup, skill frontmatter, railway.toml, Dockerfile COPY and digest pin) plus `shellcheck` in CI. It does not test any runtime behaviour and Railway does not gate deploys on it.

## 7. Deployment and persistence

- Volume `hermes-agent-volume`, 5000 MB, mounted `/data`, region europe-west4 [live]. `HERMES_HOME=/data/.hermes`, so config, `.env`, state.db, cron, memories, pending, profile and lazy packages are all on the volume [repo Dockerfile].
- Persistence across redeploys: Railway volumes survive redeploys by design, and the deploy history here has one deployment, so **I could not observe a redeploy preserving data** (inferred, not tested). Gateway `updated_at` 2026-12-07 shows the process restarted without a redeploy.
- SQLite on `/data`: Hermes already runs its own `state.db` there, so SQLite on the same volume is viable. Caveats: single replica only (true today), take care with WAL on network-like filesystems (Hermes falls back automatically), no volume backup schedule was checked **[unverified]**.
- Postgres: **none** in this project (no `DATABASE_URL`, no database service in `hermes_personal`); Hermes itself has no Postgres support (SQLite only). A separate Postgres would be a new paid Railway service. (The `remembro-backend` project has Postgres; it must not be reused for this.)

## 8. Credentials (names only)

Railway variables: `ADMIN_PASSWORD`, `ADMIN_USERNAME`, `ANTHROPIC_API_KEY`, `HERMES_DASHBOARD_BASIC_AUTH_SECRET`, `PORT`, `TAVILY_API_KEY`. No OpenRouter, no Telegram token, no database variable. Telegram is connected anyway, so the bot token must be stored in `/data/.hermes/.env` (set via dashboard) and is not visible in Railway.

## 9. Capability matrix (installed v2026.8.3)

| Capability asked in spec | Supported? | How / limit |
|---|---|---|
| Automatic session creation | Yes | Each cron run creates a fresh session; chat sessions created per chat |
| Session rotation | Yes, opt-in | `session_reset` mode daily/idle/both (default none); `/new` manual |
| Expiry / cleanup | Yes, opt-in | `sessions.auto_prune`, `auto_archive` (default off); transcripts only |
| Memory reduction / compaction | Partly | Hard char caps + agent consolidation + approval gate. No automatic summarising of the memory stores |
| Context-window management | Yes | Compression (threshold, per-model, absolute cap, aux model), optional tool-result prune |
| Per-job model config | Yes | `model`, `provider`, `base_url` per cron job |
| Model-specific fallback | **No** | One global chain (`fallback_providers` + legacy `fallback_model`); no per-model or per-job chain, no approval gate. Spec's `require_approval` cannot be expressed; "disabled" = empty chain |
| OpenRouter provider | Yes | `provider: openrouter`, `OPENROUTER_API_KEY`, live pricing metadata, `provider_routing` |
| Max retries / timeout | Yes | `agent.api_max_retries` (default 3), per-provider `request_timeout_seconds`, cron inactivity timeout. Exact config path for the provider timeout needs a check in the example config before use |
| Token/cost per model and job | Yes (read side) | state.db + insights; cost accuracy depends on pricing entry |
| Structured task storage | No built-in | Needs own SQLite/script |
| Weather APIs | No built-in tool | Fits cron `script` / `no_agent` |

## 10. Security observations (findings only, no changes made)

1. Public Railway domain; dashboard, API and chat gateway share one port. Dashboard behind HTTP basic auth (`auth_providers: basic`, cookie flow); unauthenticated `/` redirects (302). Strength of `ADMIN_PASSWORD` unknown; no rate limiting or lockout verified.
2. `GET /api/status` is unauthenticated and returns version, platform connection state, session counts and timestamps (also the Railway healthcheck). Low sensitivity, but it fingerprints the exact version.
3. `docker-entrypoint.sh` prints a generated admin password to the logs when `ADMIN_PASSWORD` is empty. Not triggered today (variable set); worth removing the echo.
4. Secrets: Railway variables for four keys; the Telegram token and anything added through the dashboard live in plaintext `.env` on the volume. Overlay is guarded against secrets by `check.py`. One Anthropic key serves primary, fallback and delegation, so a runaway loop has no separate spend ceiling; no Anthropic-side spend limit was verified.
5. Telegram access control (allowed user IDs) **[unverified]**. Anyone who can message the bot could drive an agent with terminal tools on the volume if no allowlist is set.
6. `agent.max_turns` default 500 and a 600 s inactivity-only cron timeout allow long, costly runs.
7. Deploys are not gated on CI (`checkSuites: false`); branch `setup/hermes-routing` deploys directly to production.
8. Memory approval is on, which limits poisoning by web content (Tavily) into long-term memory; skills writes are staged too (`skills.write_approval` is separate, **[unverified]** whether on).

## 11. Could not verify (summary)

Live `config.yaml` and `jobs.json`; which cron jobs exist and their schedules; actual token/cost history; context window and pricing entry of `claude-haiku-5-5`; acceptance of the model ID by the Anthropic API; data surviving a redeploy; Telegram allowlist; volume backups; which builder produced the running image; exact provider-timeout config key; whether cron `model` accepts the `model_aliases` names.

## 12. Update 2026-12-16 (state after Phase 0 was written)

Sections 2, 3 and 10 describe the 2026-12-11 state. What changed or was verified since:
- **Model layer is now OpenRouter** (PR #4, deployed 2026-12-13 19:42 UTC): `model` openrouter `anthropic/claude-haiku-5.5`, delegation `anthropic/claude-sonnet-5.5`, aliases plus `direct-haiku` / `direct-sonnet` as rollback. `OPENROUTER_API_KEY` exists as a variable name. The Sonnet failover no longer exists; the chain is now `anthropic/claude-haiku-5-5` via the direct key (same model, no escalation). PO decision 2026-12-14: keep it.
- Central model config `config/models.yaml` with CI drift check, cost report and OpenRouter smoke tests: see `docs/openrouter-integration.md`.
- Weather script (PR #5): see `docs/weather-second-source.md`.
- Railway volume has **no backups and no schedule**; see `docs/backup-design.md` (recommendation: Railway scheduled backups plus the tested script).
- Deploy gating: `checkSuites` is still false; see `docs/deploy-gate.md` for what CI covers and why Railway's Wait for CI fits it.
- Stage A baseline (read access to `state.db` / `jobs.json` approved, aggregates only): **still blocked**. Hermes has read-only aggregate endpoints (`/api/analytics/usage`, `/api/analytics/models`, no message content) but they sit behind the dashboard login and answered 401 from this session; no shell on the service is available to me. Unblocking needs either a credential supplied through the secure credential form for the dashboard host, or the PO running the two GETs and sharing the totals.
- Open from the Phase 0 list: live `config.yaml` / `jobs.json` contents, Telegram allowlist, builder (RAILPACK vs Dockerfile) and redeploy persistence (persistence: Telegram stayed connected across the six deployments since 2026-11-09 although no Telegram token is among the Railway variable names, so its credential must come from the volume; strong indirect evidence that `/data` persists, files not inspected directly).

