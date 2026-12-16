# Deploy only after green CI: what exists and what Railway needs

Checked 2026-12-16 against `avtr108/remote_project` (GitHub API) and Railway's docs (https://docs.railway.com/deployments/github-autodeploys, section "Wait for CI").

## What CI is today
- One workflow, file `.github/workflows/check.yml`, workflow name `check`, one job `check` (check run name `check`, app `github-actions`).
- Triggers: `pull_request` (all PRs) **and** `push` to `setup/hermes-routing`. Verified: runs with event `push` exist for the merges of 2026-11-10, 2026-12-13 and 2026-12-16 and all concluded `success`.
- Steps: install PyYAML 6.0.2; `scripts/check.py` (overlay is valid YAML and holds no secret-looking keys, `merge-config.py` first boot / merge / untouched keys / backup / idempotent, every `SKILL.md` frontmatter, `railway.toml`, Dockerfile COPY sources exist and base image pinned by digest); `scripts/models_config.py` (model config valid and in sync with the overlay); `python3 -I -m unittest discover -s tests -t .` (cost report, OpenRouter smoke against a fake server, weather, backup); `shellcheck docker-entrypoint.sh`.
- Not checked: that the Docker image builds, that Hermes accepts the merged config (only the merge logic is tested), live behaviour.
- No branch protection on `setup/hermes-routing` (`protected: false`): a PR with red CI can still be merged by a person; Wait for CI is what would stop the deploy, not the merge.

## Does Railway's "Wait for CI" work with it?
Yes, per the docs. Requirements and behaviour quoted from them:
- needs a GitHub workflow that runs on `push` to the deployed branch (we have it) and accepted updated GitHub permissions for the Railway app (PO, in GitHub);
- the toggle then appears in the service settings; with it on, a new deployment waits in state WAITING until every GitHub Actions check suite on the commit has finished;
- Railway looks at each workflow run's conclusion, not at single jobs, and ignores checks from other GitHub apps;
- a failed workflow skips the deployment immediately; skipped or neutral never blocks; cancelled blocks only if no other workflow on the commit succeeded; after two hours without completion the deployment is skipped.
In Railway's service config this is the field `checkSuites`, currently `false` (read-only check). Our job has `timeout-minutes: 5`, well inside the two hours. Because there is only one workflow, "every workflow succeeded" equals "check succeeded".

Consequences to know: a docs-only merge also waits for CI (no path filters), a failed CI means the commit is simply not deployed (no automatic rollback needed, the old deployment keeps running), and a re-run of the failed workflow on the same commit may be needed to get it deployed after a flake.

## Recommendation
Turn Wait for CI on after the PR carrying this note is merged, then verify with the next merge: deployment shows WAITING, then BUILDING after `check` is green. Optional extra safety later: add a `docker build` step and enable branch protection requiring `check`.
