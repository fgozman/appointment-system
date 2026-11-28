#!/usr/bin/env bash
# Values in ssh command strings expand here on purpose (paths and names, never secrets).
# shellcheck disable=SC2029
# Deploy a release (DEPLOYMENT.md 11, 12; runbook R-03). Runs on the CI runner (or an admin
# machine) inside the WireGuard network; reaches the VMs over SSH as the deploy user.
#
#   scripts/deploy.sh release <env> <sha>   the whole pipeline below; on failure redeploys
#                                           PREVIOUS_SHA (if set) and exits non-zero
#   scripts/deploy.sh roll <service>...     recreate services one at a time, each healthy
#                                           (and api back in the edge's pool) before the next
#
# release: 1 decrypt secrets → per-role env files on each VM's tmpfs; 2 realm files rendered
# and applied by keycloak-config-cli; 3 migrate once on the first host; 4/5 roll each host;
# 6 smoke suite. Images are referenced by digest (APP_IMAGE etc. set by release.yml).
#
# COMPOSE_CMD overrides the compose command for `roll` (tests use a local stack); otherwise
# commands run on the target host: `ssh <host> docker compose ...` in /opt/appointments.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
REMOTE_DIR=/opt/appointments
REMOTE_SECRETS=/run/appointments  # tmpfs on every host (DEPLOYMENT.md 6.3)

log() { printf '{"level":"%s","logger":"deploy","message":"%s"}\n' "$1" "$2" >&2; }
die() { log error "$1"; exit 1; }

# --- helpers ------------------------------------------------------------------------------

compose_on() {  # compose_on <host> <compose file> args...
  local host=$1 file=$2
  shift 2
  if [[ -n "${COMPOSE_CMD:-}" ]]; then
    # shellcheck disable=SC2086  # COMPOSE_CMD is a command line by design
    $COMPOSE_CMD "$@"
  else
    ssh "$host" "cd $REMOTE_DIR && docker compose --env-file deploy/env/$APP_ENV.env \
      --file deploy/compose/$file $(printf '%q ' "$@")"
  fi
}

compose_file() {
  if [[ "$APP_ENV" == "staging" ]]; then echo compose.staging.yml; else echo compose.app.yml; fi
}

container_health() {  # prints the health of a service's container (healthy, starting, ...)
  local host=$1 service=$2
  compose_on "$host" "$(compose_file)" ps --format '{{.Health}}' "$service" | head -n 1
}

wait_healthy() {
  local host=$1 service=$2 deadline=$((SECONDS + ${HEALTH_TIMEOUT:-300}))
  until [[ "$(container_health "$host" "$service")" == "healthy" ]]; do
    ((SECONDS < deadline)) || die "$service did not become healthy"
    sleep 2
  done
}

wait_ready() {  # api: /ready answers 200 inside the container (the edge checks the same)
  local host=$1 service=$2 deadline=$((SECONDS + ${HEALTH_TIMEOUT:-300}))
  until compose_on "$host" "$(compose_file)" exec -T "$service" python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3)" \
    >/dev/null 2>&1; do
    ((SECONDS < deadline)) || die "$service did not become ready"
    sleep 1
  done
  sleep "${EDGE_REJOIN_SECONDS:-4}"  # the edge needs two passing checks (1 s apart) to rejoin
}

roll_service() {
  local host=$1 service=$2
  log info "rolling $service on $host"
  # Stop drains the old container (SIGTERM: /ready 503 for 10 s, then in-flight requests
  # finish); the other replica serves meanwhile.
  compose_on "$host" "$(compose_file)" up --detach --no-deps --force-recreate "$service" >&2
  wait_healthy "$host" "$service"
  if [[ "$service" == api* ]]; then wait_ready "$host" "$service"; fi
}

roll() {
  local host=${ROLL_HOST:-local}
  APP_ENV=${APP_ENV:-staging}
  for service in "$@"; do roll_service "$host" "$service"; done
}

# --- release ------------------------------------------------------------------------------

load_environment() {
  APP_ENV=$1
  [[ -f "$ROOT/deploy/env/$APP_ENV.env" ]] || die "unknown environment $APP_ENV"
  set -a
  # shellcheck source=/dev/null
  source "$ROOT/deploy/env/$APP_ENV.env"
  set +a
  read -r -a HOSTS <<<"$DEPLOY_HOSTS"
}

push_files() {  # repository deploy/ and scripts/ trees and rendered files to every host
  local work=$1
  for host in "${HOSTS[@]}" "$OPS_HOST"; do
    rsync -a --delete "$ROOT/deploy/" "$host:$REMOTE_DIR/deploy/"
    rsync -a --delete "$ROOT/scripts/" "$host:$REMOTE_DIR/scripts/"
    ssh "$host" "install -d -m 0700 $REMOTE_SECRETS"
    rsync -a --chmod=F600 "$work/secrets/" "$host:$REMOTE_SECRETS/"
    rsync -a --delete "$work/realms/" "$host:$REMOTE_DIR/realms/"
  done
}

release() {
  local env=$1 sha=$2 work
  load_environment "$env"
  : "${APP_IMAGE:?set APP_IMAGE (by digest)}" "${KEYCLOAK_IMAGE:?set KEYCLOAK_IMAGE}"
  export SECRETS_DIR=$REMOTE_SECRETS
  export APP_IMAGE KEYCLOAK_IMAGE CADDY_IMAGE BACKUP_IMAGE
  export REALMS_DIR=$REMOTE_DIR/realms
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  log info "deploying $sha to $env"

  # 1. secrets → per-role env files (never written outside tmpfs on the hosts)
  sops --decrypt --output-type json "$ROOT/deploy/secrets/$env.sops.yaml" |
    uv run --frozen python "$ROOT/scripts/render_config.py" env --out "$work/secrets"
  rm -f "$work/secrets/smoke.env"  # read by this pipeline only, never stored on a host
  uv run --frozen python "$ROOT/scripts/render_config.py" realms --env "$env" \
    --domain "$DOMAIN" --out "$work/realms"
  uv run --frozen python "$ROOT/scripts/render_config.py" prometheus --env "$env" \
    --domain "$DOMAIN" --out "$work/prometheus.yml"
  push_files "$work"
  rsync -a "$work/prometheus.yml" "$OPS_HOST:$REMOTE_DIR/prometheus.yml"

  local first=${HOSTS[0]} file
  file=$(compose_file)
  compose_on "$first" "$file" pull --quiet

  # 2. realm configuration (idempotent; drift reverted)
  if [[ "$env" == "staging" ]]; then
    compose_on "$first" "$file" run --rm keycloak-config
  else
    compose_on "$first" compose.migrate.yml pull --quiet
    ssh "$first" "cd $REMOTE_DIR && docker run --rm --network host \
      --env-file $REMOTE_SECRETS/keycloak_config.env -e KEYCLOAK_URL=http://127.0.0.1:8080 \
      -e IMPORT_FILES_LOCATIONS='/config/*-realm.json' -e IMPORT_CACHE_ENABLED=false \
      -v $REALMS_DIR:/config:ro \
      adorsys/keycloak-config-cli:6.6.0-26.8.1@sha256:1fafe0823820981c5d33d0e7682a27a817f4a178ab6933387a5c2fca366f92f2"
  fi

  # 3. migrations, once, before any new container (expand/contract)
  if [[ "$env" == "staging" ]]; then
    compose_on "$first" "$file" run --rm migrate
    compose_on "$first" "$file" run --rm db-roles
  else
    compose_on "$first" compose.migrate.yml run --rm migrate
  fi

  # 4./5. roll host by host
  for host in "${HOSTS[@]}"; do
    compose_on "$host" "$file" pull --quiet
    if [[ "$env" == "staging" ]]; then
      ROLL_HOST=$host roll api-1 api-2 worker-1 worker-2 keycloak-1 keycloak-2
      compose_on "$host" "$file" up --detach caddy
    else
      ROLL_HOST=$host roll api worker keycloak
      compose_on "$host" "$file" up --detach node-exporter alloy
    fi
  done

  # 6. smoke suite (SMOKE_* from the `smoke` map of the SOPS file)
  eval "$(sops --decrypt --output-type dotenv --extract '["smoke"]' \
    "$ROOT/deploy/secrets/$env.sops.yaml" | sed 's/^/export /')"
  SMOKE_API_URL=https://api.$DOMAIN SMOKE_AUTH_URL=https://auth.$DOMAIN \
    uv run --frozen python "$ROOT/scripts/smoke_test.py"
  record_release "$sha"
  log info "deployed $sha to $env"
}

record_release() {  # what is deployed: the drill and the next rollback read it
  local sha=$1 content
  content=$(printf 'APP_ENV=%s\nRELEASE_SHA=%s\nAPP_IMAGE=%s\nKEYCLOAK_IMAGE=%s\nCADDY_IMAGE=%s\nBACKUP_IMAGE=%s\n' \
    "$APP_ENV" "$sha" "$APP_IMAGE" "$KEYCLOAK_IMAGE" "${CADDY_IMAGE:-}" "$BACKUP_IMAGE")
  for host in "${HOSTS[@]}" "$OPS_HOST"; do
    ssh "$host" "cat > $REMOTE_DIR/release.env" <<<"$content"
  done
}

load_previous_release() {  # PREVIOUS_* from the first host's release.env unless given
  local env=$1 first previous
  load_environment "$env"
  first=${HOSTS[0]}
  previous=$(ssh "$first" "cat $REMOTE_DIR/release.env 2>/dev/null" || true)
  [[ -n "$previous" ]] || return 0
  PREVIOUS_SHA=${PREVIOUS_SHA:-$(sed -n 's/^RELEASE_SHA=//p' <<<"$previous")}
  PREVIOUS_APP_IMAGE=${PREVIOUS_APP_IMAGE:-$(sed -n 's/^APP_IMAGE=//p' <<<"$previous")}
  PREVIOUS_KEYCLOAK_IMAGE=${PREVIOUS_KEYCLOAK_IMAGE:-$(sed -n 's/^KEYCLOAK_IMAGE=//p' <<<"$previous")}
}

main() {
  local command=${1:-}
  shift || true
  case "$command" in
    roll) [[ $# -gt 0 ]] || die "usage: deploy.sh roll <service>..."; roll "$@" ;;
    release)
      [[ $# -eq 2 ]] || die "usage: deploy.sh release <env> <sha>"
      load_previous_release "$1"
      if ! (release "$1" "$2"); then
        log error "release of $2 to $1 failed"
        if [[ -n "${PREVIOUS_SHA:-}" && -n "${PREVIOUS_APP_IMAGE:-}" ]]; then
          log info "redeploying $PREVIOUS_SHA"
          APP_IMAGE=$PREVIOUS_APP_IMAGE KEYCLOAK_IMAGE=${PREVIOUS_KEYCLOAK_IMAGE:-$KEYCLOAK_IMAGE} \
            release "$1" "$PREVIOUS_SHA" || log error "rollback failed: follow runbook R-03"
        fi
        exit 1
      fi
      ;;
    *) die "usage: deploy.sh release <env> <sha> | roll <service>..." ;;
  esac
}

main "$@"
