# hermes_personal

Personal Hermes Agent on Railway. Based on [arjunkomath/hermes-agent-railway-template](https://github.com/arjunkomath/hermes-agent-railway-template), image pinned to the official `nousresearch/hermes-agent` release.

## Model routing (`hermes-overlay.yaml`)

| Role | Model |
|---|---|
| Chat main loop: tool calls, reasoning | `anthropic/claude-sonnet-5.6` via OpenRouter |
| Cron jobs (pinned per job) | `anthropic/claude-haiku-5.5` via OpenRouter |
| Delegated subagents | `anthropic/claude-sonnet-5.6` via OpenRouter |
| Switch in chat | `/model sonnet`, `/model haiku`; rollback to direct Anthropic: `/model direct-sonnet` |
| Interview skill | `skills/personal/onboarding-interview`, run with `/onboarding-interview` |
| Failover | Haiku via the direct Anthropic key (cross-provider, same price class); no automatic step up to Sonnet |
| Memory | Saves need approval (`memory.write_approval`); review with `/memory pending` |
| Web search | Tavily; needs `TAVILY_API_KEY` in Railway variables |
| Google Calendar and Drive | `hermes-scripts/google_access.py`; needs `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` in Railway variables, then one login in the chat ("Google verbinden") |
| Google Maps and pollen | `skills/personal/google-maps` on Google's MCP server (`mcp_servers.google_maps` in the overlay); needs `GOOGLE_MAPS_API_KEY` in Railway variables. Restrict the key to "Maps Experience agent tools" (`mapstools.googleapis.com`) and set a daily quota in Google Cloud |
| Bus, tram, train | `skills/personal/transit`: ask "Wann kommt die Bahn nach Ehrenfeld?"; `hermes-scripts/transit.py` on [Transitous](https://transitous.org/api/) (no key; open-source and non-commercial use only) |
| Daily briefing | `skills/personal/daily-briefing`, set up with `/daily-briefing` (creates a cron job) |
| Trip weather | `skills/personal/trip-weather`: ask "Feldberg morgen" or any place and day; `hermes-scripts/weather.py --mode trip` (Open-Meteo + DWD, geocoding for other places, asks when a name is ambiguous) |
| Remembro helper | `skills/personal/remembro-helper`, snapshot of the Remembro project plus an idea inbox |

On every boot `merge-config.py` merges the overlay into `/data/.hermes/config.yaml`. Git wins for the keys in the overlay. It never blocks startup, and writes `config.yaml.bak` before changing anything.

## Secrets

Never commit keys. Set `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `TAVILY_API_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD` and channel tokens in Railway variables or the Hermes dashboard.

## Matrix

Hermes can answer on Matrix and Telegram at the same time. The image already contains the Matrix and encryption libraries. The channel stays off until these Railway variables exist:

| Variable | Value |
|---|---|
| `MATRIX_ALLOWED_USERS` | your own Matrix ID, e.g. `@you:matrix.org`. **Set it before or together with the login**: Hermes has terminal access |
| `MATRIX_HOMESERVER` | `https://matrix-client.matrix.org` for matrix.org |
| `MATRIX_USER_ID`, `MATRIX_PASSWORD` | the bot's own account, not yours |
| `MATRIX_DEVICE_ID` | any fixed name, e.g. `HERMESBOT`; keeps the encryption identity across restarts |
| `MATRIX_E2EE_MODE` | `required` |
| `MATRIX_RECOVERY_KEY` | the bot account's recovery key from Element |

Then open a direct chat with the bot and send `!sethome` if reminders should arrive there. Existing cron jobs keep their own delivery target. Encryption keys are stored on the volume in `/data/.hermes/platforms/matrix/store`; do not delete them. Rollback: remove the `MATRIX_*` variables.

## Checks

`python3 scripts/check.py` (needs PyYAML) validates the overlay (valid YAML, no secrets), runs `merge-config.py` against a sample config (first boot, merge, untouched keys, backup, idempotent), checks every `SKILL.md` frontmatter, `railway.toml` and the Dockerfile's `COPY` sources and pinned base image. CI (`.github/workflows/check.yml`) runs it plus `shellcheck docker-entrypoint.sh` on every PR.
