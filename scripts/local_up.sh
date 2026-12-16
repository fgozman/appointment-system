#!/usr/bin/env bash
# Local manual-testing stack: Postgres + Keycloak (docker compose), migrations, a company
# and company admin that match the `test` realm user, and the API on http://localhost:8000.
#
#   scripts/local_up.sh          # start everything (safe to rerun; restarts the API)
#   scripts/local_up.sh stop     # stop the API only
#   scripts/local_up.sh down     # stop the API and the containers (data kept)
#
# Writes .local/env.sh (source it for TOKEN / get_token) and .local/api.log.
# Local only: uses the test realm's direct-grant client and test-only credentials.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
STATE="$ROOT/.local"
PID_FILE="$STATE/api.pid"
LOG_FILE="$STATE/api.log"
ENV_FILE="$STATE/env.sh"
mkdir -p "$STATE"

API_URL=http://localhost:8000
KEYCLOAK_URL=http://localhost:8080
REALM="test"
CLIENT_ID=test-client
TEST_USER=admin@acme-clinic.test
TEST_PASSWORD=test-only-password # test realm only (deploy/keycloak/test-realm.json)
DATABASE_URL=postgresql+asyncpg://appointments:appointments@localhost:5432/appointments
OIDC_CUSTOMERS_ISSUER="$KEYCLOAK_URL/realms/$REALM"
OIDC_CUSTOMERS_CLIENTS=admin-console,appointments-cli,$CLIENT_ID

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

stop_api() {
  if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    local pid
    pid=$(cat "$PID_FILE")
    kill "$pid"
    # The API keeps serving for SHUTDOWN_DRAIN_SECONDS (default 10) after SIGTERM.
    for _ in $(seq 1 60); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    kill -0 "$pid" 2>/dev/null && die "API (pid $pid) did not stop within 30 s"
    echo "API stopped (pid $pid)"
  fi
  rm -f "$PID_FILE"
}

case "${1:-up}" in
  up) ;;
  stop) stop_api; exit 0 ;;
  down) stop_api; docker compose down; exit 0 ;;
  *) die "usage: $0 [up|stop|down]" ;;
esac

for tool in docker uv curl jq; do
  command -v "$tool" >/dev/null || die "$tool is required"
done

# --- 1. Postgres and Keycloak ------------------------------------------------------------
step "1. Starting Postgres and Keycloak"
uv sync --quiet
docker compose up -d --wait postgres keycloak
if [[ $(curl -s -o /dev/null -w '%{http_code}' "$KEYCLOAK_URL/realms/$REALM") != 200 ]]; then
  echo "realm '$REALM' missing: applying deploy/keycloak/*-realm.json"
  docker compose --profile config run --rm keycloak-config
fi

# --- 2. Migrations -----------------------------------------------------------------------
step "2. Migrating the database"
export DATABASE_URL
for attempt in 1 2 3 4 5 6 7 8 9 10; do
  if uv run alembic upgrade head >/dev/null 2>"$STATE/alembic.err"; then
    echo "database at head"
    break
  fi
  [[ $attempt == 10 ]] && { cat "$STATE/alembic.err"; die "migration failed"; }
  sleep 2 # Postgres restarts once after its first initialisation
done

# --- 3. Token for the test user ----------------------------------------------------------
step "3. Getting a token for $TEST_USER"
get_token() {
  curl -sf -X POST "$KEYCLOAK_URL/realms/$REALM/protocol/openid-connect/token" \
    -d grant_type=password -d client_id="$CLIENT_ID" \
    -d username="$TEST_USER" -d password="$TEST_PASSWORD" -d scope=openid |
    jq -r .access_token
}
TOKEN=$(get_token) || die "could not get a token from Keycloak"
CLAIMS=$(jq -R 'split(".")[1] | gsub("-"; "+") | gsub("_"; "/")
  | . + (["", "===", "==", "="][length % 4]) | @base64d | fromjson' <<<"$TOKEN")
SUB=$(jq -r .sub <<<"$CLAIMS")
EMAIL=$(jq -r .email <<<"$CLAIMS")
ORG_ALIAS=$(jq -r '.organization | keys[0]' <<<"$CLAIMS")
ORG_ID=$(jq -r '.organization | to_entries[0].value.id' <<<"$CLAIMS")
UUID_RE='^[0-9a-f-]{36}$'
[[ $SUB =~ $UUID_RE && $ORG_ID =~ $UUID_RE ]] || die "unexpected token claims: $CLAIMS"
echo "sub=$SUB organization=$ORG_ALIAS ($ORG_ID)"

# --- 4. Company and company admin matching the token -------------------------------------
step "4. Creating company '$ORG_ALIAS' and its admin user"
psql_local() { docker compose exec -T postgres psql -U appointments -d appointments -At -v ON_ERROR_STOP=1 "$@"; }
psql_local -v alias="$ORG_ALIAS" -v org_id="$ORG_ID" -v sub="$SUB" -v email="$EMAIL" >/dev/null <<'SQL'
WITH company AS (
  INSERT INTO companies (name, slug, default_language, idp_organization_id)
  VALUES ('Acme Clinic', :'alias', 'en', :'org_id')
  ON CONFLICT (slug) DO UPDATE SET idp_organization_id = EXCLUDED.idp_organization_id
  RETURNING id
)
INSERT INTO company_users (company_id, idp_subject, email, roles, status)
SELECT id, :'sub', :'email', ARRAY['company_admin'], 'active' FROM company
ON CONFLICT (company_id, email) DO UPDATE SET idp_subject = EXCLUDED.idp_subject, status = 'active';
SQL
COMPANY_ID=$(psql_local -v alias="$ORG_ALIAS" <<<"SELECT id FROM companies WHERE slug = :'alias'")
echo "company_id=$COMPANY_ID"

# --- 5. API ------------------------------------------------------------------------------
step "5. Starting the API on $API_URL"
stop_api
if lsof -iTCP:8000 -sTCP:LISTEN -t >/dev/null 2>&1; then
  die "port 8000 is in use by another process (lsof -iTCP:8000 -sTCP:LISTEN)"
fi
DATABASE_URL="$DATABASE_URL" \
  OIDC_CUSTOMERS_ISSUER="$OIDC_CUSTOMERS_ISSUER" \
  OIDC_CUSTOMERS_CLIENTS="$OIDC_CUSTOMERS_CLIENTS" \
  APP_ENV=local \
  nohup uv run uvicorn appointments.main:app --port 8000 >"$LOG_FILE" 2>&1 &
echo $! >"$PID_FILE"
for _ in $(seq 1 30); do
  [[ $(curl -s -o /dev/null -w '%{http_code}' "$API_URL/ready") == 200 ]] && break
  kill -0 "$(cat "$PID_FILE")" 2>/dev/null || { tail -20 "$LOG_FILE"; die "API exited"; }
  sleep 1
done
[[ $(curl -s -o /dev/null -w '%{http_code}' "$API_URL/ready") == 200 ]] || die "API not ready, see $LOG_FILE"
ME=$(curl -s -H "Authorization: Bearer $TOKEN" "$API_URL/v1/me")
jq -e '.type == "company_user"' <<<"$ME" >/dev/null || die "GET /v1/me failed: $ME"

cat >"$ENV_FILE" <<EOF
# Generated by scripts/local_up.sh; source it: . .local/env.sh
export API=$API_URL
export KEYCLOAK=$KEYCLOAK_URL
export COMPANY_ID=$COMPANY_ID
get_token() {
  curl -sf -X POST "$KEYCLOAK_URL/realms/$REALM/protocol/openid-connect/token" \\
    -d grant_type=password -d client_id=$CLIENT_ID \\
    -d username=$TEST_USER -d password=$TEST_PASSWORD -d scope=openid | jq -r .access_token
}
TOKEN=\$(get_token)
export TOKEN
EOF

# --- Settings ----------------------------------------------------------------------------
step "Ready. Settings"
cat <<EOF
API                     $API_URL   (Swagger UI: $API_URL/docs, log: $LOG_FILE)
Keycloak                $KEYCLOAK_URL   (admin console: admin / admin)
Postgres                localhost:5432  db=appointments user=appointments password=appointments

API process environment
  DATABASE_URL            $DATABASE_URL
  OIDC_CUSTOMERS_ISSUER   $OIDC_CUSTOMERS_ISSUER
  OIDC_CUSTOMERS_CLIENTS  $OIDC_CUSTOMERS_CLIENTS
  APP_ENV                 local
  ANTHROPIC_API_KEY       ${ANTHROPIC_API_KEY:+set (free-text chat enabled)}${ANTHROPIC_API_KEY:-not set (chat works with quick replies only)}

Test login (realm '$REALM', client '$CLIENT_ID', direct grant)
  user                    $TEST_USER
  password                $TEST_PASSWORD
  sub                     $SUB
  organization            $ORG_ALIAS ($ORG_ID)
  company_id              $COMPANY_ID
  principal               $(jq -c '{type, roles, scopes}' <<<"$ME")

Next (step 6)
  . .local/env.sh                                        # sets TOKEN (valid 5 min; rerun to refresh)
  curl -s -H "Authorization: Bearer \$TOKEN" \$API/v1/me | jq
  scripts/local_demo.sh                                  # add resources/services, book, cancel
  scripts/local_chat.sh                                  # chat with the assistant as a client
  scripts/local_up.sh stop | down                        # stop the API | API and containers
EOF
