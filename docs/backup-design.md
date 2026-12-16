# Volume and task-store backup design

Status 2026-12-14: design plus a tested script. **Nothing is installed or scheduled in production, no database or cron job is created.** The task store itself (SQLite on `/data`, approved) is a later step.

## Why
Railway shows no backups and no backup schedule for the Hermes volume `hermes-agent-volume` (read-only check on 2026-12-14: `backups: []`, `schedules: []`). Everything that matters lives on that one 5 GB volume: `/data/.hermes` (config, memories, cron `jobs.json`, `state.db` with session and cost history, pending approvals, profile) and later `/data/tasks/tasks.db`. A bad migration, a corrupted SQLite file or a deleted volume currently means total loss.

## What is saved
| Item | Method | Reason |
|---|---|---|
| `/data/tasks/tasks.db` (when it exists) | SQLite online backup API, then `PRAGMA integrity_check` and row counts in a manifest | consistent copy while the agent writes (WAL) |
| `/data/.hermes/state.db` | same | session, token and cost history for the budget report |
| `config.yaml`, `cron/jobs.json`, `memories/`, `pending/`, `profile/` | one `tar.gz` | small, restores the agent's setup and memory |
| `.hermes/.env` | **excluded** by default (`--include-env` to add) | holds secrets (Telegram token); keep them out of copies that may leave the volume |

Not saved: `lazy-packages`, logs, caches, `sessions` transcript files (large, rebuildable or disposable).

## How often, how long
Daily at 03:30 Europe/Berlin, after the 03:00-04:00 quiet window. Keep the newest backup of each of the last 7 days plus the newest of each of the last 4 ISO weeks (at most 11 copies, the newest is never deleted). Recovery point objective 24 h; recovery time target under 15 minutes by hand. Size: `tasks.db` is tiny; `state.db` size is **unverified** (check with `ls -l` before enabling; 11 copies must stay well under 20 % of the volume, the job should fail loudly when free space is below that).

## Where: Railway volume backups are the better fit; the script is a complement
Railway's own volume backups (docs: https://docs.railway.com/volumes/backups, read 2026-12-16):
- Cover "all content stored in volumes", the docs name SQLite as an example, so `state.db`, `tasks.db`, memories and `jobs.json` are all in.
- Schedules per volume, several at once: daily (every 24 h, kept 6 days), weekly (every 7 days, kept 27 days), monthly (every 30 days, kept 89 days). Manual backups possible; restore from the service's Backups tab (stages a new volume mount, you click Deploy; the old volume stays unmounted, not deleted).
- Price: backups are incremental and copy-on-write; only data exclusive to a backup is billed, "at the same rate as volumes": USD 0.15 per GB per month (https://docs.railway.com/pricing/plans, Volume Storage). For a few MB of SQLite data this is cents per month. Exact amount depends on how much changes between snapshots (state.db growth); **unverified** until a schedule runs once.
- Limits and caveats from the docs: manual backups are limited to 50 % of the volume size; backups can only be restored into the same project and environment; wiping the volume deletes its backups; the feature is described as still under development. Whether the current workspace plan (a personal workspace, plan not visible to me) may use scheduled backups is **unverified**; the docs state default schedules only for Pro and Enterprise databases and "everything else starts with no schedule".
- Currently: no backups, no schedule (Railway read API, 2026-12-14).

Recommendation (PO decides): enable a daily plus weekly Railway schedule on `hermes-agent-volume` (activates a metered feature, so it needs the PO's OK) and keep the script only for what Railway cannot do: a consistent, verified SQLite copy before risky operations (schema migration, manual restore drills) and a cheap `restore-check` that proves a copy opens and passes `integrity_check`. Railway snapshots are crash-consistent volume copies, not application-aware; SQLite in WAL mode normally recovers from that, but the script's online backup is the safer artifact for the task store. If the PO prefers zero extra cost, run the script daily on the volume and accept that it does not survive volume loss.

Other options: off-site export of the newest `backup-*` directory to storage the PO owns (needs a host allow-list and a credential via `request_credential`, so also an approval).

## Tooling (this PR)
`scripts/backup/sqlite_backup.py` (stdlib only): `backup`, `restore-check`, `restore --target <empty dir>`.
- Opens sources read-only, never creates a database, writes only below `--dest`.
- Builds each backup in a hidden temp dir and renames it into place only after checksums and integrity pass: a failure leaves no partial backup.
- `restore` refuses a non-empty target, so it can never overwrite live data.
- Exit codes: 0 ok, 1 problem or no backup, 2 usage, 3 I/O or SQLite error (a cron wrapper turns non-zero into a Telegram message).
Tests (`tests/test_sqlite_backup.py`, 9 cases, in CI): round trip, secrets excluded, sources untouched and no DB created, consistency under a concurrent writer, corruption detected, no partial backup on failure, rotation, restore refuses non-empty target, CLI.

## Restore test
- `restore-check` unpacks the newest backup into a temp dir, verifies manifest checksums and runs `integrity_check` on each restored database. Run it weekly (no LLM involved).
- A real drill, restoring into `/data/restore-test` and starting a throw-away Hermes or opening the DB with the task tool, before the task store goes live, after every schema change, and every quarter. Write the result in `docs/operations-runbook.md` when that exists.
- Restore into production: stop the service (or pause cron), restore into an empty directory, compare with `manifest.json`, then move files into place. Always keep the current files as `*.before-restore`.

## Scheduling (not done, for the approval step)
A Hermes cron job with `no_agent: true` and `script` set runs the script on schedule and delivers its stdout; empty output stays silent, so print only on failure (wrapper). Scripts must live under `/data/.hermes/scripts/`, which needs a small Dockerfile `COPY` and an entrypoint step, plus creating the job in `jobs.json` through the `cronjob` tool. All three change production: separate PR and PO approval, rollback is pausing the job and deleting `/data/backups`.
