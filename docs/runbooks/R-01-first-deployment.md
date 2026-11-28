# R-01 First deployment of a new environment

Alerts: `CertExpiry`. Related: DEPLOYMENT.md 2–8, 11, 14, 16; R-02.

## 1. Infrastructure (EU region only)

1. Create the private network, VMs (app-vm-1, app-vm-2, ops-vm; staging: one VM) from the
   provider's minimal image, managed PostgreSQL 16 (primary + standby, PITR on, TLS
   required), two object storage buckets (`backups-<env>` in a second zone, `langfuse-<env>`)
   and the managed load balancer (production).
2. On every VM run `deploy/vm/bootstrap.sh` (as root, once): security updates, Docker
   Engine, SSH on the private interface only, firewall per DEPLOYMENT.md 4, deploy user,
   tmpfs `/run/appointments`, `/var/lib/node_exporter/textfile` writable by uid 70.
3. WireGuard on ops-vm (UDP 51820): the only administrative entry point.
4. DNS: `api.<domain>`, `auth.<domain>` → load balancer (staging: the VM);
   `grafana.<domain>`, `langfuse.<domain>` → ops-vm private address (VPN only).
5. Load balancer: TLS certificates for api/auth, HTTP→HTTPS redirect, TLS 1.2 minimum;
   `api` → app VMs :8000 health `/ready`; `auth` → app VMs :8080 health `:9000/health/ready`,
   only `/realms/*` and `/resources/*` except `/realms/master/*` (DEPLOYMENT.md 10).

## 2. Databases and roles

1. As the provider's admin user create databases `appointments`, `keycloak`, `langfuse`,
   the owner role `app_owner` (LOGIN, owns `appointments`), and roles `keycloak`, `langfuse`
   limited to their databases.
2. Run migrations once (R-03 step 3 does it on every release): they create `app_api`,
   `app_jobs`, `app_platform`, `app_readonly` as NOLOGIN.
3. Give them logins: `deploy/postgres/provision_roles.sh` with the `db_roles` env file
   (connection as the provider admin, `APP_API_PASSWORD`, `APP_JOBS_PASSWORD`,
   `APP_PLATFORM_PASSWORD`, `APP_READONLY_PASSWORD`). Idempotent; rerun after a rotation (R-07).
   Staging runs it as the one-shot `db-roles` service.
4. `app_api`: `statement_timeout` 30 s and `idle_in_transaction_session_timeout` 60 s are
   set by the same script (DEPLOYMENT.md 7.3).

## 3. Secrets

1. Create `deploy/secrets/<env>.sops.yaml` with the maps of DEPLOYMENT.md 6.3 (`common`,
   `api`, `worker`, `migrate`, `keycloak`, `keycloak_config`, `db_roles`, `backup`, `caddy`,
   `ops`; staging also `postgres`), encrypt with the environment's age recipients:
   `sops --encrypt --age <recipients> --in-place deploy/secrets/<env>.sops.yaml`.
2. Put the age private key on the target VMs (`/root/.config/sops/age/keys.txt`, 0400) and
   in the CI secret store. Keep two offline copies (DEPLOYMENT.md 14).
3. `api` must hold `DATABASE_URL` (app_api), `PLATFORM_DATABASE_URL` (app_platform),
   `KEYCLOAK_ADMIN_CLIENT_SECRET`; `worker` `DATABASE_URL` (app_jobs); `migrate`
   `DATABASE_URL` (app_owner); `common` `WEBHOOK_SECRET_ENCRYPTION_KEY`
   (`openssl rand -base64 32`). Production refuses to start without them (T-D-19), and with
   `ANTHROPIC_API_KEY` set.

## 4. Keycloak and realms

1. First start: `keycloak.env` holds `KC_BOOTSTRAP_ADMIN_USERNAME`/`_PASSWORD` (temporary).
2. `scripts/deploy.sh release <env> <sha>` renders realm files for the environment and runs
   `keycloak-config-cli`; production gets `platform` and `customers` only.
3. Set the `appointments-admin` client secrets in both realms to the SOPS values
   (admin console over VPN), then follow R-02 to replace the bootstrap admin.
4. Configure each realm's SMTP (Brevo SMTP key).

## 5. Application

1. `scripts/deploy.sh release <env> <sha>` (R-03): decrypt, render, migrate, roll both VMs, smoke.
2. First platform admin (once): on app-vm-1
   `docker compose -f deploy/compose/compose.app.yml run --rm api appointments bootstrap-platform-admin --email <ops address>`.
3. Ops VM: `docker compose --env-file deploy/env/<env>.env -f deploy/compose/compose.ops.yml up -d`
   (staging adds `-f deploy/compose/compose.ops.staging.yml`).

## 6. Smoke company (once per environment)

The smoke suite (`scripts/smoke_test.py`, T-D-11) books and cancels with a synthetic company.

1. Platform admin: `POST /v1/platform/companies` `{"name": "Smoke Check", "slug": "smoke-check",
   "admin_email": "<ops mailbox>"}`; accept the invitation, enrol MFA.
2. As that admin create an API key: `POST /v1/api-keys` `{"name": "Smoke", "kind": "secret",
   "scopes": ["admin", "booking", "staff", "conversation"]}` (staff: the smoke booking is
   cancelled as staff).
3. Store in the `smoke` map of the SOPS file (read by the release pipeline only):
   `SMOKE_API_KEY`, `SMOKE_READONLY_DATABASE_URL` (app_readonly), and on staging
   `SMOKE_TEST_USER`/`SMOKE_TEST_PASSWORD` (test realm). Production sets `SMOKE_SKIP=token`.
4. The smoke company's catalogue (service "Smoke check", resource "Smoke room", hours) is
   created by the first smoke run.

## 7. Verify

- `uv run python scripts/smoke_test.py --env <env>` passes (T-D-11).
- Grafana shows targets up; the blackbox probes `probe_api_ready`, `probe_auth_discovery`
  and `probe_certificates` succeed (T-D-20).
- The backup job wrote `/var/lib/node_exporter/textfile/backup.prom` after its first run;
  run the restore drill once (`scripts/restore_drill.sh`, T-D-10).

## CertExpiry

Managed certificates renew automatically; an alert means renewal failed. Check the load
balancer's certificate status (DNS still pointing to it, CAA records), staging: `docker
compose logs caddy` for ACME errors. Renew manually in the provider console if needed.
