#!/usr/bin/env bash
# Restore drill (T-D-10; DEPLOYMENT.md 14; runbook R-04). Monthly from drill.yml on the ops
# VM; any admin can run it. Restores the newest `appointments` dump into a scratch database
# on the same server, runs the migrations check and the smoke suite against it, removes it.
#
# Environment:
#   APP_IMAGE, BACKUP_IMAGE   images by digest (the release in production)
#   DRILL_NETWORK             docker network that reaches the database server
#   DRILL_DB_HOST             database host name on that network
#   BACKUP_ENV_FILE           the backup job's env file (libpq admin connection, rclone remote)
#   DRILL_ENV_FILE            APP_OWNER_PASSWORD, APP_API_PASSWORD, APP_READONLY_PASSWORD,
#                             SMOKE_API_KEY (the smoke company is part of the restored data)
#   BACKUP_STORE_VOLUME       optional extra volume for the backup container (tests: local remote)
#   TEXTFILE_DIR              where restore_drill_last_success_timestamp_seconds is written
#   DRILL_ID                  optional suffix of the scratch names
#
# Prints the smoke suite's JSON lines plus {"check": "restore"|"migrations", ...}; exit 0
# only when every check passed. Never prints secrets.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${APP_IMAGE:?}" "${BACKUP_IMAGE:?}" "${DRILL_NETWORK:?}" "${DRILL_DB_HOST:?}"
: "${BACKUP_ENV_FILE:?}" "${DRILL_ENV_FILE:?}" "${TEXTFILE_DIR:?}"
set -a
# shellcheck source=/dev/null
source "$DRILL_ENV_FILE"
set +a
: "${APP_OWNER_PASSWORD:?}" "${APP_API_PASSWORD:?}" "${APP_READONLY_PASSWORD:?}" "${SMOKE_API_KEY:?}"

id=${DRILL_ID:-$(date -u +%H%M%S)}
scratch="drill_$(date -u +%Y%m%d)_${id}"
api="drill-api-${id}"
store_args=()
if [[ -n "${BACKUP_STORE_VOLUME:-}" ]]; then store_args=(--volume "$BACKUP_STORE_VOLUME"); fi

result() { printf '{"check": "%s", "ok": %s}\n' "$1" "$2"; }

admin_sql() {  # SQL as the backup job's admin connection, against the `postgres` database
  docker run --rm --network "$DRILL_NETWORK" --env-file "$BACKUP_ENV_FILE" \
    --entrypoint psql "$BACKUP_IMAGE" -v ON_ERROR_STOP=1 -At --dbname postgres -c "$1"
}

cleanup() {
  docker rm --force "$api" >/dev/null 2>&1 || true
  admin_sql "DROP DATABASE IF EXISTS \"$scratch\" WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# 1. the newest dump, restored as app_owner (database-level grants are not in a dump)
if ! docker run --rm --network "$DRILL_NETWORK" --env-file "$BACKUP_ENV_FILE" \
  "${store_args[@]}" --tmpfs /tmp:size=4g --entrypoint sh "$BACKUP_IMAGE" -c "
    set -eu
    latest=\$(backup.sh latest appointments)
    [ -n \"\$latest\" ] || { echo 'no backup found' >&2; exit 1; }
    backup.sh fetch appointments /tmp/appointments.dump
    createdb --owner app_owner '$scratch'
    pg_restore --no-owner --role=app_owner --exit-on-error --dbname '$scratch' /tmp/appointments.dump
    psql -v ON_ERROR_STOP=1 -q --dbname '$scratch' -c \
      'GRANT CONNECT ON DATABASE \"$scratch\" TO app_api, app_jobs, app_platform, app_readonly'
  " >&2; then
  result restore false
  exit 1
fi
result restore true

# 2. migrations check: upgrading the restored data to this release reaches the heads
owner_url="postgresql+asyncpg://app_owner:${APP_OWNER_PASSWORD}@${DRILL_DB_HOST}:5432/${scratch}"
if docker run --rm --network "$DRILL_NETWORK" --read-only --tmpfs /tmp \
  -e DATABASE_URL="$owner_url" "$APP_IMAGE" sh -c '
    alembic upgrade head >&2 && python -c "
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from appointments.config import DatabaseSettings
from appointments.db.migrations import applied_revisions, expected_heads
async def main():
    engine = create_async_engine(DatabaseSettings().database_url)
    async with engine.connect() as conn:
        assert await applied_revisions(conn) == expected_heads()
    await engine.dispose()
asyncio.run(main())
"'; then
  result migrations true
else
  result migrations false
  exit 1
fi

# 3. a temporary API on the restored data, and the smoke suite against it (API checks)
api_url="postgresql+asyncpg://app_api:${APP_API_PASSWORD}@${DRILL_DB_HOST}:5432/${scratch}"
docker run --detach --name "$api" --network "$DRILL_NETWORK" --read-only --tmpfs /tmp \
  -e APP_ENV=staging -e DATABASE_URL="$api_url" -e PUBLIC_BASE_URL="http://$api:8000" \
  -e OIDC_PLATFORM_ISSUER=https://auth.drill.invalid/realms/platform \
  -e OIDC_CUSTOMERS_ISSUER=https://auth.drill.invalid/realms/customers \
  "$APP_IMAGE" >/dev/null
for _ in $(seq 60); do
  if docker exec "$api" python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3)" \
    >/dev/null 2>&1; then break; fi
  sleep 1
done
readonly_url="postgresql://app_readonly:${APP_READONLY_PASSWORD}@${DRILL_DB_HOST}:5432/${scratch}"
docker run --rm --network "$DRILL_NETWORK" --read-only \
  --volume "$ROOT/scripts:/smoke:ro" \
  -e SMOKE_API_URL="http://$api:8000" -e SMOKE_AUTH_URL="http://auth.drill.invalid" \
  -e SMOKE_SKIP=oidc,token -e SMOKE_API_KEY -e SMOKE_READONLY_DATABASE_URL="$readonly_url" \
  "$APP_IMAGE" python /smoke/smoke_test.py

# 4. record the success (BackupMissing's sibling: a dashboard panel shows the last drill)
tmp="$TEXTFILE_DIR/.restore_drill.prom.$$"
{
  echo "# HELP restore_drill_last_success_timestamp_seconds Unix time of the last passed drill."
  echo "# TYPE restore_drill_last_success_timestamp_seconds gauge"
  echo "restore_drill_last_success_timestamp_seconds $(date -u +%s)"
} >"$tmp"
mv "$tmp" "$TEXTFILE_DIR/restore_drill.prom"
