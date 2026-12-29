#!/bin/sh
set -eu

dashboard_username="${HERMES_DASHBOARD_BASIC_AUTH_USERNAME:-${ADMIN_USERNAME:-admin}}"
dashboard_password="${HERMES_DASHBOARD_BASIC_AUTH_PASSWORD:-${ADMIN_PASSWORD:-}}"

if [ -z "$dashboard_password" ]; then
    dashboard_password="$(python -c 'import secrets; print(secrets.token_urlsafe(16))')"
    echo "Generated admin password: $dashboard_password"
fi

dashboard_secret="${HERMES_DASHBOARD_BASIC_AUTH_SECRET:-}"
if [ -z "$dashboard_secret" ]; then
    dashboard_secret="$(
        ADMIN_PASSWORD="$dashboard_password" python -c \
            'import base64, hashlib, os; print(base64.b64encode(hashlib.sha256(("hermes-dashboard-session:" + os.environ["ADMIN_PASSWORD"]).encode()).digest()).decode())'
    )"
fi

export HERMES_DASHBOARD_PORT="${HERMES_DASHBOARD_PORT:-${PORT:-8080}}"
export HERMES_DASHBOARD_BASIC_AUTH_USERNAME="$dashboard_username"
export HERMES_DASHBOARD_BASIC_AUTH_PASSWORD="$dashboard_password"
export HERMES_DASHBOARD_BASIC_AUTH_SECRET="$dashboard_secret"

# Cron scripts must live under $HERMES_HOME/scripts; git wins on every boot.
mkdir -p "${HERMES_HOME:-/data/.hermes}/scripts" \
    && cp /usr/local/share/hermes-scripts/*.py "${HERMES_HOME:-/data/.hermes}/scripts/" \
    || echo "[scripts] sync failed, continuing"

# Hands the Google OAuth client from the Railway variables to google_access.py (no-op without them).
python /usr/local/share/hermes-scripts/google_access.py sync-client \
    || echo "[google] client sync failed, continuing"

python /usr/local/bin/hermes-merge-config || echo "[overlay] merge step failed, continuing"

exec /opt/hermes/docker/entrypoint-dispatch.sh "$@"
