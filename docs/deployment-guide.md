# Deployment guide (EU hosting)

How the appointment platform is hosted and operated. The binding specification is
`DEPLOYMENT.md`; this guide walks through it in the order you need it. Runbooks with the
exact steps live in [`docs/runbooks/`](runbooks/README.md); every variable is in
[`docs/environment.md`](environment.md).

## 1. What runs where

Everything runs in one EU region, backups in a second EU zone (DEPLOYMENT.md 1, 3).

| Piece | Production | Staging |
| --- | --- | --- |
| Edge | Provider's managed load balancer (TLS, HTTP→HTTPS, path rules) | Caddy (`appointments-caddy`, `deploy/caddy/Caddyfile`) |
| API and worker | `api` + `worker` on app-vm-1 and app-vm-2 (`compose.app.yml`) | `api-1`, `api-2`, `worker-1`, `worker-2` (`compose.staging.yml`) |
| Identity | Keycloak, one node per app VM, clustered (jdbc-ping; TCP 7800/57800 between the VMs) | `keycloak-1`, `keycloak-2` |
| Database | Managed PostgreSQL 16, primary + standby, PITR | PostgreSQL container |
| Observability, traces, backups | ops VM (`compose.ops.yml`: Langfuse, Prometheus, Alertmanager, Loki, Grafana, exporters, Alloy, backup job) | the same stack on the staging VM (`compose.ops.yml` + `compose.ops.staging.yml`) |

Choose an EU provider with VMs, a private network, a managed load balancer, managed
PostgreSQL 16 with PITR and S3-compatible object storage, for example Hetzner, OVHcloud or
Scaleway. Sign data processing agreements with it and with Twilio, Brevo and the model
provider. The production model route must process in the EU: Claude on AWS Bedrock or
Google Vertex in an EU region, Mistral, or self-hosted Ollama. Production refuses the
direct Anthropic API (T-D-19).

Sizing: app VMs 4 vCPU / 8 GB, ops VM 4 vCPU / 16 GB, staging one VM 4 vCPU / 16 GB;
PostgreSQL starts at 2 vCPU / 8 GB. Scale `api` and `worker` horizontally (DEPLOYMENT.md 15).
Before launch, run the load test on staging with the planned number of companies:
`LOAD_COMPANIES=<n> LOAD_DURATION=15m uv run pytest tests/deploy/test_load_baseline.py`
(T-P10-02, SPEC 13 targets).

## 2. Public surface

Only `api.<domain>` and `auth.<domain>` are public, on HTTPS 443 (80 redirects). The edge
forwards `/realms/*` and `/resources/*` on `auth` (never `/realms/master/*` or `/admin/*`)
and never routes `/metrics`. Grafana, Langfuse, the Keycloak admin console and SSH are
reachable only over WireGuard on the ops VM (UDP 51820). The firewall rules per VM role are
in `deploy/vm/bootstrap.sh` (checked against DEPLOYMENT.md 4); compose files bind every
private port to the private address (T-D-03). T-D-07 and T-D-08 verify the edge on staging.

## 3. First deployment

Follow [R-01](runbooks/R-01-first-deployment.md):

1. VMs, private network, managed database, buckets, load balancer, DNS.
2. `deploy/vm/bootstrap.sh <role> …` on every VM.
3. Databases and the `app_owner` role; after the first migration
   `deploy/postgres/provision_roles.sh` gives `app_api`, `app_jobs`, `app_platform` and
   `app_readonly` their logins.
4. `deploy/secrets/<env>.sops.yaml` with one map per role, encrypted with age.
5. `scripts/deploy.sh release <env> <sha>`, the bootstrap admin replacement
   ([R-02](runbooks/R-02-keycloak-admin-access.md)), the first platform admin, the smoke
   company.

## 4. Releases

A merge to `main` runs `release.yml`:
1. Build the four images and record their SBOMs.
2. Scan with Trivy: fixable critical or high findings fail the release; time-limited
   exceptions live only in `deploy/security/trivyignore.yaml`.
3. Push the images tagged with the commit SHA.
4. Deploy to staging and run the smoke suite and the staging tests.
5. After approval by a second person, deploy the same digests to production.

The deploy, `scripts/deploy.sh release`, runs these steps:
1. Render the secrets per role onto each host's tmpfs.
2. Apply the realm files with keycloak-config-cli, which reverts drift.
3. Run migrations once (expand/contract).
4. Roll each host, one service at a time; a draining API container leaves the pool before
   it stops (T-D-12).
5. Run the smoke suite.
6. On failure, redeploy the previous release recorded in `release.env`.

Details and manual rollback: [R-03](runbooks/R-03-release-and-rollback.md). The app never
migrates on startup.

## 5. Operating it

- **Alerts** (DEPLOYMENT.md 13.2) go to email and the on-call chat; each links its runbook.
  External probes check `api` `/ready`, `auth` discovery and the certificates (T-D-20).
- **Jobs and dead letters:** the workers poll with `SKIP LOCKED`, and two of them never
  send a reminder twice (T-D-14). `JobLag`, `NotificationFailures` and `WebhookDeadLetters`
  lead to [R-06](runbooks/R-06-dead-letters-and-notification-failures.md).
- **Backups:**
  - Production: provider PITR (RPO 5 min).
  - Daily `pg_dump` of `appointments` and `keycloak` through an rclone crypt remote into the
    second-zone bucket, kept 14 days.
  - `BackupMissing` alerts when either kind is older than 26 h.
  - Restores: [R-04](runbooks/R-04-point-in-time-restore.md).
  - A monthly restore drill (`drill.yml`, T-D-10) proves the dumps restore and work.
- **Key rotation:** every secret has a procedure in
  [R-07](runbooks/R-07-secret-rotation.md). This includes zero-downtime rotation of the
  webhook encryption key (`WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` and
  `appointments reencrypt-webhook-secrets`).
- **Incidents:** [R-08](runbooks/R-08-break-glass-and-incidents.md) (including a leaked
  API key). Keycloak upgrades: [R-09](runbooks/R-09-keycloak-upgrade.md). Suspending a
  company and data subject requests: [R-10](runbooks/R-10-suspension-export-erasure.md).
  Full rebuild elsewhere: [R-05](runbooks/R-05-full-rebuild.md).

## 6. Privacy in operations

- Logs carry ids, never contacts, message text, tokens or keys. T-D-16 scans the logs of a
  staging smoke run.
- Langfuse spans carry ids, models, tokens and cost only.
- Platform admins never read a company's business data. Data subject requests go through
  the company (SPEC 14).
- Expired data leaves the backups when they age out, within at most 30 days.

## 7. Verifying a deployment locally

The whole staging topology runs on a laptop with Docker (8 GB of memory is enough):

```bash
uv run pytest tests/deploy/test_compose_up.py      # images build, stack healthy (T-P10-04)
uv run pytest -m staging                           # edge, smoke, workers, Keycloak, rolling deploy, logs, load
uv run pytest -m drill                             # backup and restore drill
KEEP_STAGING_STACK=1 uv run pytest tests/deploy/test_compose_up.py   # keep it running to explore
```

Against real staging, set `STAGING_API_URL`, `STAGING_AUTH_URL`, `STAGING_DOCKER_HOST`,
`STAGING_LOKI_URL` and the `SMOKE_*` variables; `deploy.yml` does that after every staging
deploy.
