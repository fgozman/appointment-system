# R-03 Normal release, and rollback to a previous image

Alerts: `ApiErrorRate`, `ApiLatency` (when caused by a release). Related: DEPLOYMENT.md 11, 12.

## Normal release (automated by `release.yml` → `deploy.yml`)

`scripts/deploy.sh release <env> <sha>` does, in order, and stops at the first failure:

1. Decrypt `deploy/secrets/<env>.sops.yaml` and render the per-role env files onto the
   VMs' tmpfs (`scripts/render_config.py env`), the realm files and `prometheus.yml`.
2. Apply the realm files with `keycloak-config-cli` (cache off: drift is reverted).
3. Run `migrate` once on app-vm-1 (`compose.migrate.yml`, app_owner). Migrations are
   expand/contract, so the running release keeps working.
4. Roll app-vm-1: `docker compose pull`, then `up -d` per service; each new `api`
   container must report `/ready` before the next step. The old container drains:
   on SIGTERM `/ready` answers 503 for 10 s (the load balancer takes it out), then
   in-flight requests finish (max 30 s).
5. Roll app-vm-2 the same way.
6. Run the smoke suite (`scripts/smoke_test.py`, T-D-11).
7. On failure: redeploy the previous `<sha>` (automatic when `release.yml` passes
   `PREVIOUS_SHA` and `PREVIOUS_APP_IMAGE`) (`scripts/deploy.sh release <env> <previous sha>`)
   and alert the on-call channel.

Production requires a second person's approval in GitHub.

## Rollback

1. Find the previous good release: `git log --first-parent main` or the `release.yml` runs;
   the image tag is the commit SHA.
2. `APP_IMAGE=<previous image by digest> scripts/deploy.sh release production <previous sha>`.
3. Migrations are not downgraded in production: the previous release works with the
   expanded schema. If a migration itself is broken, roll forward with a fix. A downgrade
   (`alembic downgrade -1`) needs a maintenance window and a database backup taken first.

## Checks during a release

- Grafana "API" dashboard: 5xx rate, p95 latency per route.
- `docker compose ps` on each VM: all `healthy`.
