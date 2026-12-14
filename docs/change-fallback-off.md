# Change: turn the Haiku to Sonnet failover off

Decision: PO, 2026-12-14. Status: draft, not deployed. Merging to `setup/hermes-routing` deploys it.

## Diff (runtime effect)
`hermes-overlay.yaml`, replaces the `fallback_providers` block:
```yaml
fallback_providers: []
fallback_model: []
```
`scripts/check.py` now fails if either key is not an empty list, and the merge test proves a failover already present in `config.yaml` is cleared. README row updated. The Sonnet delegation (`delegation.model: claude-sonnet-5-5`) is unchanged on purpose.

## Behaviour after deploy
- A rate limit, overload or connection error on Haiku is retried by Hermes (`agent.api_max_retries`, default 3) and then surfaces as an error (chat: error message, cron: failed run). No other model is tried.
- Why two keys: Hermes builds the chain from `fallback_providers` plus legacy `fallback_model` (`hermes_cli/fallback_config.py`, `get_fallback_chain`). Lists are replaced by the overlay merge, so both empty lists give an empty chain even if a dashboard edit once set `fallback_model`.

## Rollback (previous values)
Set in `hermes-overlay.yaml` (do not just delete the lines, the merge never removes keys):
```yaml
fallback_providers:
  - provider: anthropic
    model: claude-sonnet-5-5
fallback_model: []
```
Revert this PR's commit the same way, or edit the file in Railway's dashboard config and redeploy. Every merge writes `/data/.hermes/config.yaml.bak` first (state before the merge).

## Post-deploy checklist
1. Railway deploy status SUCCESS; `GET /api/status` returns `overall: ok`, version `0.20.0`, Telegram `connected`.
2. Boot log contains `[overlay] merged [...] into /data/.hermes/config.yaml` (or `already up to date` on a second boot).
3. Read-only: `/data/.hermes/config.yaml` has `fallback_providers: []` and `fallback_model: []` (dashboard config view or shell), and `model.default` is still `claude-haiku-5-5`.
4. Send one short chat message: normal answer, session model shown is Haiku.
5. Next scheduled cron run (daily briefing, if it exists) still delivers.
6. No fallback activation line in the logs (search for "fallback").
