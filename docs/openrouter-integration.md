# OpenRouter integration: model config, budget, test plan

Status 2026-12-14. Basis: PO decisions of 2026-12-14. This PR adds no runtime change: nothing here is copied into the image, and `hermes-overlay.yaml` is untouched. `scripts/check.py` and CI now keep `config/models.yaml` and the overlay in sync.

## 1. What is already live (read from the repo and Railway, no secrets)

PR #4 (merged 2026-12-13, deployed 19:42 UTC, deployment `95369a0f`) switched production to OpenRouter: `model` = `anthropic/claude-haiku-5.5`, delegation = `anthropic/claude-sonnet-5.5`, aliases `haiku`/`sonnet` via OpenRouter and `direct-haiku`/`direct-sonnet` via the Anthropic key, and a failover to the same Haiku through the direct key. The earlier Phase 0 audit described the state before this. `OPENROUTER_API_KEY` exists as a variable name on the service. The Mastra project uses a different OpenRouter account and is not touched.

## 2. Central model configuration

`config/models.yaml` is the single place for ids, prices, limits and budget. Tiers `default`, `lightweight`, `reasoning`; code and docs refer to tiers, never to ids. `scripts/models_config.py` validates it (no key values, `lightweight <= default <= reasoning` in price, no costlier fallback, bounded retries and timeout, budget between 0 and 10) and fails CI when the overlay's `model.default`, `delegation.model` or fallback chain disagree with it.

Hermes cannot read this file itself. Today a tier change means editing `config/models.yaml` and the overlay together (CI catches a mismatch). A later step can generate the overlay block from the file; not done here to keep the live config untouched.

Hermes facts used (source `v2026.8.3`): provider `openrouter` with `OPENROUTER_API_KEY`; per-job `model`/`provider`/`base_url` on cron jobs; one global fallback chain, no per-model chain and no approval gate; `agent.api_max_retries` default 3; `agent.max_turns` default 500 (also used by cron); cron inactivity timeout 600 s (`HERMES_CRON_TIMEOUT`). I found no dollar budget setting in Hermes' example config, so budgets are enforced outside it (section 4).

## 3. Model shortlist (OpenRouter public list, fetched 2026-12-14)

Source: https://openrouter.ai/api/v1/models, fields `pricing`, `context_length`, `supported_parameters`. Prices USD per 1M tokens. "tools" = `tools` and `tool_choice` listed in `supported_parameters`. Quality and real tool-call behaviour in Hermes are **unverified** until Stage B runs.

| Tier | Model id | In / Out | Context | Tools | Note |
|---|---|---|---|---|---|
| default (live) | `anthropic/claude-haiku-5.5` | 0.10 / 0.50 | 1,000,000 | yes | cache read 0.01 |
| reasoning (live) | `anthropic/claude-sonnet-5.5` | 2.00 / 10.00 | 1,000,000 | yes | 20x Haiku price |
| lightweight candidate | `qwen/qwen3.7-flash` | 0.03 / 0.13 | 1,000,000 | yes | max out 65,536 |
| lightweight candidate | `nvidia/nemotron-3.5-lightning` | 0.02 / 0.09 | 1,048,576 | yes | |
| lightweight candidate | `deepseek/deepseek-v4.1-flash` | 0.05 / 0.48 | 1,048,576 | yes | |
| reasoning candidate | `anthropic/claude-opus-5.5` | 4.00 / 20.00 | 1,000,000 | yes | only for explicit escalation |

Cheaper non-Anthropic models save little in absolute terms (Haiku is already USD 0.10 per 1M input), so the first Stage B comparison should be Haiku via OpenRouter versus Haiku via the Anthropic key. Third-party models need a privacy check (OpenRouter provider data policies, `provider_routing`) before any personal data goes to them: **unverified**. OpenRouter's credit purchase fee and per-key credit limits: **unverified here**, check in the OpenRouter dashboard.

## 4. Budget: USD 10 over 3-6 months = USD 1.70-3.30 per month (plan: 2.50)

Assumption (unverified, replace with the baseline): one Hermes call sends about 12k input tokens (system prompt, tools, history) and returns 0.8k.

| Model | Cost per call | Calls per month for USD 2.50 |
|---|---|---|
| Haiku 5.5 | 0.0016 | ~1,500 (~50 a day) |
| Sonnet 5.5 | 0.032 | ~78 (~2.6 a day) |

The Sonnet delegation is the budget risk: a handful of delegated tasks a day would use the whole month. Cache reads (10x cheaper input) lower both numbers if Hermes' prompt caching works through OpenRouter, **unverified**.

Layers of control, strongest first:
1. **OpenRouter key credit limit** (dashboard, PO action): a hard stop no code can bypass. Recommended: limit on the Hermes key equal to the remaining credit; low-balance email.
2. **Hermes limits** (config, needs approved production PR): `agent.api_max_retries: 2`, `agent.max_turns` for cron 20, `HERMES_CRON_TIMEOUT` 300, per-request timeout 60 s. Values are in `config/models.yaml` `limits`.
3. **Cost log and alert**: `scripts/cost_report.py` reads `state.db` read-only (tokens, `actual_cost_usd` or estimate, model, cron job id from the session id) and exits 1 at 70 % and 2 at 100 % of the monthly budget; per-job limits flagged. A later `no_agent` cron can run it weekly and send the output to Telegram, no LLM involved. Sessions without a price are counted as "unpriced", never as free.
4. **No silent escalation**: fallback only to the same model; `reasoning` tier only through `/model sonnet`, delegation, or an explicit per-job `model`.

## 5. Stages

- **Stage A, baseline (no production change):** needs read access to `/data/.hermes/state.db` (PO decision open). Run `python3 scripts/cost_report.py --db <copy of state.db> --month 2026-11` and `--month 2026-12`: per model and per cron job, tokens, calls, unpriced sessions. Compare Nov (direct Anthropic) with Dec 13+ (OpenRouter): cost per call, latency if present, error counts. Without the file the baseline stays "unverified"; the formula assumptions above stay placeholders.
- **Stage B, test (no production change):** `OPENROUTER_API_KEY=... python3 scripts/openrouter_smoke.py --live --tier default` (then `--tier reasoning`, `--model <candidate>`). It checks key info, a plain call and a forced tool call with `max_tokens` 16 and 64, retries at most `limits.max_retries` times, stops at the first failure, never prints the key, and only sends it to openrouter.ai or localhost. A full run costs well under USD 0.001 on Haiku. I did not run it: no key in this session and paid calls need the PO's go. CI runs the same code against a local fake server (auth failure, invalid id, no credit, 429 with Retry-After, persistent 429, 5xx, missing tool call, model switching, key not leaked).
- **Stage C, production:** already done for Haiku and Sonnet by PR #4. What remains for production, each as a separate approved PR: Hermes limits (item 2), the failover decision, lightweight tier once a candidate passes Stage B, a weekly cost report job.

## 6. Open items for the PO

1. Failover: keep the same-model direct-Anthropic fallback (recommended: it adds outage resilience and cannot raise cost) or switch it off (draft diff on branch `claude/hermes-fallback-off`).
2. Set a credit limit on the OpenRouter key.
3. Allow read access to `state.db` (a copy is enough) for Stage A.
4. Approve the Hermes limits PR (retries 2, cron max_turns 20, cron timeout 300).
5. Decide whether third-party lightweight models may see personal data at all.

## 7. Rollback

This PR: revert it, no runtime effect. Live routing rollback is unchanged from PR #4: `/model direct-haiku` for a session, or revert PR #4 (overlay returns to the Anthropic key; because the merge never deletes keys, set the old values explicitly).
