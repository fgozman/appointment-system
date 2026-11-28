# Appointment System — Deployment Specification v1

> **For the coding agent.** This file defines **where and how** every component runs. `SPEC.md` defines what
> the system does; `AGENTS.md` defines how to work (TDD). Deployment work follows the same rules: write the
> verification test first (section 19), then the configuration that makes it pass.
>
> **Usage with pi:** `pi @SPEC.md @DEPLOYMENT.md "Implement the deployment tasks of Phase 10"`.
> Earlier phases pick up the parts listed in section 19.2.

---

## Contents

1. Decisions
2. Environments
3. Topology and components
4. Network, domains and public surface
5. Container images
6. Configuration and secrets
7. PostgreSQL
8. Keycloak
9. Langfuse
10. Edge: load balancer, reverse proxy and TLS
11. Database migrations and releases
12. CI/CD pipeline
13. Observability and alerting
14. Backups and disaster recovery
15. Scaling and capacity
16. Security hardening
17. Runbooks
18. Repository layout additions
19. Verification tests
20. Out of scope

---

## 1. Decisions

| Topic | Decision | Status |
| --- | --- | --- |
| Region | EU only, for every component and every backup | Decided (SPEC) |
| Hosting model | EU cloud provider with VMs, private network, managed load balancer, managed PostgreSQL 16 and S3-compatible object storage (examples: Hetzner, OVHcloud, Scaleway) | Default chosen; provider is a configuration detail |
| Orchestration | Docker Engine + Docker Compose on VMs; one compose project per VM role | Default chosen; Kubernetes variant in 3.4 |
| Images | Built in CI, pushed to a private EU-reachable registry (GitHub Container Registry or provider registry), tagged with the git SHA, never `latest` | Decided |
| Identity provider | Keycloak 26.x (26.8.2 pinned), two nodes, own database | Decided (SPEC 10.4) |
| LLM observability | Langfuse v3 self-hosted on the ops VM | Decided (SPEC) |
| Metrics, logs, alerts | Prometheus, Loki, Grafana, Alertmanager, self-hosted on the ops VM | Default chosen |
| Secrets | SOPS-encrypted files in git (age keys), decrypted on the VM at deploy time | Default chosen |
| Admin access | WireGuard VPN to the private network; no public SSH | Default chosen |
| Production model route | Claude on AWS Bedrock or Google Vertex in an EU region, Mistral, or self-hosted Ollama; never the direct Anthropic API with real client data | Decided (SPEC 12.3) |
| Availability target | 99.9% monthly; RPO 5 min; RTO 1 h | 99.9% decided (SPEC 13); RPO/RTO default chosen |

Changing a "default chosen" item means updating this file in the same commit.

---

## 2. Environments

| Environment | Purpose | Where | Data | Model route | Messaging |
| --- | --- | --- | --- | --- | --- |
| `local` | Development | Developer machine, `compose.dev.yml` | Seed/test data | Anthropic API (dev key) or `FakeChatModel` | Fakes (console output) |
| `ci` | Automated tests | CI runner, testcontainers | Generated per test | `FakeChatModel` only | Fakes |
| `staging` | Release candidate, smoke tests, demos | One EU VM, `compose.staging.yml`, same images as production | Synthetic test companies only | Anthropic API allowed (no real client data) | Twilio test credentials, Brevo sandbox/test list |
| `production` | Live | Section 3 | Real client data | EU route only | Twilio and Brevo live |

Rules: the same image digest moves from staging to production; configuration differs only through environment variables and secrets; no production data is copied to any other environment.

---

## 3. Topology and components

### 3.1 Production layout

```
                Internet (HTTPS 443 only)
                         │
              ┌──────────▼───────────┐
              │ Managed load balancer │  TLS certs for api.<domain>, auth.<domain>
              └───────┬─────────┬────┘
        private network│         │
          ┌────────────▼─┐   ┌───▼──────────┐
          │  app-vm-1    │   │  app-vm-2    │   each: api, worker, keycloak
          └──────┬───────┘   └──────┬───────┘
                 │   private network │
     ┌───────────▼───────────────────▼───────────┐
     │ Managed PostgreSQL 16 (primary + standby)  │  databases: appointments, keycloak, langfuse
     └────────────────────────────────────────────┘
          ┌──────────────┐        ┌───────────────────────────────┐
          │   ops-vm     │        │ Object storage (EU)            │
          │ langfuse,    │        │ backups, WAL archive,          │
          │ prometheus,  │        │ langfuse blobs, loki chunks    │
          │ loki,grafana │        └───────────────────────────────┘
          └──────────────┘
     Admins reach ops-vm, Keycloak admin console and SSH only through WireGuard.
```

### 3.2 Components

| Component | Image | Runs on | Replicas | CPU / RAM (limit) | Ports (private) | State |
| --- | --- | --- | --- | --- | --- | --- |
| `api` | `appointments:<sha>` (`uvicorn`, one process per container; scale by adding containers or VMs) | app-vm-1, app-vm-2 | 1 per VM | 1 vCPU / 1 GB | 8000 HTTP, 8000 `/metrics` | Stateless |
| `worker` | `appointments:<sha>` (`appointments worker`) | app-vm-1, app-vm-2 | 1 per VM | 0.5 vCPU / 512 MB | 9100 `/metrics` | Stateless (jobs use `SKIP LOCKED`) |
| `migrate` | `appointments:<sha>` (`alembic upgrade head`) | app-vm-1, one-shot per release | 0–1 | — | — | — |
| `keycloak` | `appointments-keycloak:<version>-<sha>` | app-vm-1, app-vm-2 | 1 per VM, clustered | 2 vCPU / 2 GB | 8080 HTTP, 9000 management | Stateless (state in DB) |
| `keycloak-config` | `adorsys/keycloak-config-cli` pinned (6.6.0-26.8.1), `IMPORT_CACHE_ENABLED=false` | CI/CD job against production | one-shot | — | — | — |
| `langfuse-web`, `langfuse-worker` | `langfuse/langfuse`, `langfuse/langfuse-worker` pinned v3 (3.227.1) | ops-vm | 1 each | 1 vCPU / 2 GB each | 3000 | Postgres + ClickHouse + Redis + object storage |
| `clickhouse` | `clickhouse/clickhouse-server` pinned | ops-vm | 1 | 2 vCPU / 4 GB | 8123, 9000 | Local volume, backed up |
| `redis` | `valkey/valkey` pinned | ops-vm | 1 | 0.25 vCPU / 512 MB | 6379 | Ephemeral queue |
| `prometheus`, `alertmanager`, `loki`, `grafana` | official images pinned | ops-vm | 1 each | 0.5–1 vCPU / 1–2 GB each | 9090, 9093, 3100, 3001 | Local volumes; Loki chunks in object storage |
| `alloy` (Grafana Alloy; promtail is end-of-life) | pinned | every VM | 1 per VM | 0.25 vCPU / 256 MB | — | — |
| `blackbox-exporter`, `postgres-exporter` | official images pinned | ops-vm | 1 each | 0.25 vCPU / 256 MB each | 9115, 9187 | — (uptime/TLS probes; database metrics as `app_readonly`) |
| `node-exporter` | pinned | every VM | 1 per VM | small | 9101 | — |
| PostgreSQL 16 | managed service | provider | primary + standby | start 2 vCPU / 8 GB | 5432 | PITR enabled |

VM baseline: app VMs 4 vCPU / 8 GB each; ops VM 4 vCPU / 16 GB; staging one VM 4 vCPU / 16 GB running everything, with two `api`, two `worker` and two `keycloak` containers (rolling deploys, duplicate-free jobs and Keycloak failover are tested there: T-D-12, T-D-14, T-D-17) and one of everything else.

### 3.3 Staging and local

- `compose.staging.yml`: the app tier of 3.2 on one VM (`api-1`, `api-2`, `worker-1`, `worker-2`, `keycloak-1`, `keycloak-2`, one-shot `migrate`, `db-roles` and `keycloak-config`), PostgreSQL as a container, and Caddy (`deploy/docker/caddy.Dockerfile`: stock Caddy plus the `caddy-ratelimit` module for the per-IP limit) as reverse proxy with automatic TLS for `api.staging.<domain>` and `auth.staging.<domain>`; only Caddy publishes ports (80, 443). The ops stack runs on the same VM from `compose.ops.yml` plus `compose.ops.staging.yml` (joins the `appointments-staging` network; its backup job makes the daily dump).
- `compose.dev.yml`: `postgres`, `keycloak` (`start-dev --import-realm`, embedded dev database in the `keycloak-data` volume, `127.0.0.1:8080`), a one-shot `keycloak-config` service (profile `config`, `adorsys/keycloak-config-cli` pinned, cache off so drift is reverted), a `worker` service (profile `worker`, built from `app.Dockerfile`, `appointments worker`, healthcheck on its `/metrics`, no published ports; locally it connects as the database owner because the roles are `NOLOGIN`), optional `langfuse` stack (profile `langfuse`: web on `127.0.0.1:${LANGFUSE_PORT:-3000}`, worker, its own PostgreSQL, ClickHouse, Valkey and MinIO, unpublished; a project with the local-only keys `pk-lf-local`/`sk-lf-local` is created on first start; MinIO's publisher ships only `latest`, so it is pinned by digest alone) and `mailpit` for emails (profile `mail`, UI on `127.0.0.1:8025`). The API runs on the host with `uvicorn --reload`.

### 3.4 Kubernetes variant (when needed)

Not built in v1. If adopted later: Kustomize or Helm for `api` and `worker` (Deployments + HPA), Keycloak Operator for Keycloak, CloudNativePG or a managed database, External Secrets for secrets, ingress-nginx or Traefik with cert-manager, Langfuse Helm chart. The images, environment variables, health endpoints and tests of this file stay the same.

---

## 4. Network, domains and public surface

| Domain | Points to | Public paths |
| --- | --- | --- |
| `api.<domain>` | Load balancer → `api:8000` on both app VMs | `/v1/*`, `/health`, `/ready`, `/docs` and `/openapi.json` (staging only; production behind VPN unless decided otherwise) |
| `auth.<domain>` | Load balancer → `keycloak:8080` on both app VMs | `/realms/*`, `/resources/*` only; `/admin/*` and `/realms/master/*` blocked at the edge |
| `grafana.<domain>`, `langfuse.<domain>` | ops-vm, **VPN only** | — |

Firewall rules:

- Internet → load balancer: TCP 443 (and 80 for redirect only).
- Load balancer → app VMs: 8000 (api) and 8080 (keycloak) on the private network.
- App VM ↔ app VM: 7800 and 57800 (Keycloak cluster traffic: JGroups data and failure detection; jdbc-ping discovery), private network only.
- App VMs → PostgreSQL: 5432 private. App VMs → ops-vm: Loki 3100, Langfuse 3000 (traces), Prometheus scrapes inbound from ops-vm.
- Outbound from app VMs: Twilio, Brevo, the model provider, the container registry, object storage; nothing else.
- Management ports (Keycloak 9000, `/metrics`) never reachable through the load balancer.
- WireGuard on ops-vm (UDP 51820) is the only administrative entry point; SSH listens on the private interface only.

Inbound provider callbacks (`/v1/inbound/*`) are public by necessity and protected by signature checks (SPEC 10.2).

---

## 5. Container images

### 5.1 Application image (`deploy/docker/app.Dockerfile`)

- Multi-stage: build with `uv` into a virtualenv; runtime on `python:3.12-slim` (pinned digest).
- Runs as a non-root user (`uid 10001`); read-only root filesystem; writable `/tmp` only.
- Same image for `api`, `worker`, `migrate` and the admin CLI; the command selects the role.
- `HEALTHCHECK` calls `/health` (api) or the worker's `/metrics` endpoint.
- OCI labels: source repository, git SHA, build date. SBOM generated in CI.
- No secrets, `.env` files or test data in any layer.

### 5.2 Keycloak image (`deploy/docker/keycloak.Dockerfile`)

```dockerfile
FROM quay.io/keycloak/keycloak:26.x.y AS builder        # pin the exact patch version
ENV KC_DB=postgres KC_HEALTH_ENABLED=true KC_METRICS_ENABLED=true
RUN /opt/keycloak/bin/kc.sh build

FROM quay.io/keycloak/keycloak:26.x.y
COPY --from=builder /opt/keycloak/ /opt/keycloak/
ENTRYPOINT ["/opt/keycloak/bin/kc.sh", "start", "--optimized"]
```

Optional custom login theme goes into the builder stage.

### 5.3 Version pinning

Every third-party image is pinned to an exact version and digest in compose files. A scheduled CI job (weekly) opens a pull request for available updates (Renovate or Dependabot); updates pass staging before production.

---

## 6. Configuration and secrets

### 6.1 Application (`api`, `worker`, `migrate`)

| Variable | Example / note | Secret |
| --- | --- | --- |
| `APP_ENV` | `local`, `staging`, `production` | No |
| `DATABASE_URL` | `postgresql+asyncpg://app_api@…/appointments` (api), `app_jobs` (worker), `app_owner` (migrate) | Yes |
| `PLATFORM_DATABASE_URL` | connection as `app_platform` | Yes |
| `OIDC_PLATFORM_ISSUER`, `OIDC_CUSTOMERS_ISSUER` | `https://auth.<domain>/realms/platform`, `…/realms/customers` | No |
| `OIDC_AUDIENCE`, `OIDC_ALLOWED_ALGS` | `appointments-api`, `RS256,ES256` | No |
| `KEYCLOAK_ADMIN_URL`, `KEYCLOAK_ADMIN_CLIENT_ID`, `KEYCLOAK_ADMIN_CLIENT_SECRET` | private URL `http://keycloak:8080`; service-account client | Secret: client secret |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `TWILIO_SMS_FROM` | | Yes (token) |
| `BREVO_API_KEY`, `BREVO_WEBHOOK_TOKEN`, `EMAIL_FROM` | | Yes |
| `MODEL_PROVIDER_CREDENTIALS` | per provider: AWS role or keys for Bedrock, GCP service account for Vertex, Mistral key, Ollama URL | Yes |
| `WEBHOOK_SECRET_ENCRYPTION_KEY` | 32-byte key for encrypting webhook signing secrets | Yes |
| `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` | only during a rotation (R-07): the old key, decrypt only | Yes |
| `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | private URL on ops-vm | Yes (secret key) |
| `LOG_LEVEL` | `INFO` | No |
| `SHUTDOWN_DRAIN_SECONDS` | `10` (drain period after `SIGTERM`, section 10) | No |
| `PUBLIC_BASE_URL` | `https://api.<domain>` (links in messages; also the URL Twilio signs callbacks for) | No |
| `WORKER_POLL_SECONDS`, `WORKER_METRICS_PORT` | `5`, `9100` (worker only) | No |

The app (`api` and `worker`) refuses to start in `production` if: direct Anthropic API credentials are set (`ANTHROPIC_API_KEY`), any required variable is missing or empty (`DATABASE_URL`, `PLATFORM_DATABASE_URL`, `OIDC_PLATFORM_ISSUER`, `OIDC_CUSTOMERS_ISSUER`, `KEYCLOAK_ADMIN_CLIENT_SECRET`, `WEBHOOK_SECRET_ENCRYPTION_KEY`, `PUBLIC_BASE_URL`), or the `OIDC_*` issuers or `PUBLIC_BASE_URL` are not HTTPS. The worker requires only `DATABASE_URL`, `WEBHOOK_SECRET_ENCRYPTION_KEY` and `PUBLIC_BASE_URL` (least privilege: no Keycloak admin secret, no `app_platform` URL). The error names the variables, never their values. Models are chosen in the registry (SPEC 12.3), so production also refuses `provider: anthropic` there: `PUT /v1/model-registry/{node}` answers 422 and the model factory treats such a row as unavailable. `migrate` reads only `DATABASE_URL`.

### 6.2 Keycloak

| Variable | Value |
| --- | --- |
| `KC_DB_URL`, `KC_DB_USERNAME`, `KC_DB_PASSWORD` | `keycloak` database, dedicated user (secret) |
| `KC_HOSTNAME` | `https://auth.<domain>` |
| `KC_PROXY_HEADERS` | `xforwarded` |
| `KC_HTTP_ENABLED` | `true` (TLS terminates at the load balancer; private network only) |
| `KC_CACHE_STACK` | `jdbc-ping` (nodes discover each other through the database) |
| `KC_BOOTSTRAP_ADMIN_USERNAME`, `KC_BOOTSTRAP_ADMIN_PASSWORD` | first start only; removed after a named admin with MFA exists (runbook R-02) |
| `KC_LOG_CONSOLE_OUTPUT` | `json` |

### 6.3 Secrets handling

- Secrets live in `deploy/secrets/<env>.sops.yaml`, encrypted with SOPS + age. Age private keys exist only on the target VMs and in the CI secret store.
- Deploy decrypts to tmpfs-mounted env files readable only by the deploy user; containers read them via `env_file`. The SOPS file has one map per role: `common`, `api`, `worker`, `migrate`, `keycloak`, `keycloak_config`, `db_roles`, `postgres` (staging), `backup`, `caddy` and `ops`; `scripts/render_config.py env` writes `common` merged with each role's map to `/run/appointments/<role>.env` (`ops` to `ops.env`), so each container gets only its own secrets (`api`, `worker` and `migrate` each have their own `DATABASE_URL`: `app_api`, `app_jobs`, `app_owner`).
- Rotation: every secret has an owner and a rotation runbook (R-07); rotate at least yearly and immediately after suspected exposure.
- CI runs `gitleaks` on every push; a plaintext secret fails the build.

---

## 7. PostgreSQL

### 7.1 Instances and databases

One managed PostgreSQL 16 cluster (primary + synchronous or asynchronous standby, automatic failover) with three databases: `appointments`, `keycloak`, `langfuse`. Extensions in `appointments`: `btree_gist`, `citext` (created by the first migration as `app_owner`).

### 7.2 Roles (`appointments` database)

| Role | Used by | Privileges |
| --- | --- | --- |
| `app_owner` | `migrate` job only | Owns schema; DDL |
| `app_api` | `api` | DML on tenant tables; subject to RLS; no DDL |
| `app_jobs` | `worker` | DML; `BYPASSRLS` |
| `app_platform` | platform routes in `api` | Only `companies`, `company_users`, `security_events` |
| `app_readonly` | Grafana / support queries over VPN | `SELECT` on non-personal views only |

Keycloak and Langfuse each use their own role, limited to their database.

### 7.3 Settings

- TLS required for all connections (`sslmode=verify-full` with the provider CA).
- Connection pools: API async pool size 10 per container (one process each), worker pool 5; Keycloak default pool 100 max per node is reduced to 30. Total stays below the instance's `max_connections` with 30% headroom. Add PgBouncer (transaction mode) only when this is exceeded; RLS with `SET LOCAL` works in transaction mode.
- `statement_timeout` 30 s for `app_api`; `idle_in_transaction_session_timeout` 60 s.
- Point-in-time recovery enabled (section 14).

---

## 8. Keycloak

- **Cluster:** two nodes (one per app VM) using `jdbc-ping`; the load balancer health-checks `GET :9000/health/ready` (management port, private) and routes `auth.<domain>` to both nodes. Sticky sessions are not required.
- **Realms as code:** `deploy/keycloak/platform-realm.json`, `customers-realm.json` (production), `test-realm.json` (local, CI, staging only).
  - First production start: no import; the pipeline runs `keycloak-config-cli` to create realms.
  - Every later change: `keycloak-config-cli` applies the realm files idempotently in the deploy pipeline (users are never managed through these files).
  - The files in git hold local URLs (dev's `--import-realm` and T-P2-43 use them as they are); the deploy renders copies with the environment's URLs (`scripts/render_config.py realms`: `http://localhost:8000` → `https://api.<domain>`, `http://localhost:3000` → `https://langfuse.<domain>`; any other `localhost` fails; production gets no `test-realm`). Placeholders are not used because Keycloak's import (`${VAR}`) and keycloak-config-cli (`$(env:VAR)`) disagree on the syntax. T-P2-44 lints both the git and the rendered production files.
  - Changes made in the admin console must be exported back to git; the next deploy overwrites drift.
- **Admin access:** admin console only over VPN (`/admin` blocked at the edge). The temporary bootstrap admin is replaced by named, MFA-protected admins (runbook R-02).
- **API service accounts:** one confidential client per realm (`appointments-admin`, client-credentials only) with only the realm-management roles needed: `platform` realm `manage-users`, `view-users`, `query-users`; `customers` realm the same plus `manage-organizations`, `view-organizations` (Keycloak 26.7+). No `view-realm` or `manage-realm`. The client carries the `kc-admin-api` client scope (admin API audience, required by Keycloak 26.8+) and a client-role mapper. Its service-account user and role mappings are the only users defined in realm files. Secrets in SOPS, never in the realm files.
- **Email:** each realm's SMTP settings point to Brevo SMTP with a dedicated SMTP key.
- **Sizing:** 2 vCPU / 2 GB per node covers the expected load. Only company users log in (clients never do) and the API validates tokens locally, so about 10,000 users need under one vCPU by Keycloak's sizing guide (1 vCPU per 15 password logins/s or 120 refresh requests/s). Scale by adding nodes behind the load balancer.
- **Upgrades:** patch releases rolled node by node; minor and major releases tested on staging first with the migration notes; plan a short maintenance window when the database schema changes.
- **Backups:** covered by PostgreSQL PITR; realm configuration is in git.

---

## 9. Langfuse

- Self-hosted v3 on ops-vm: `langfuse-web`, `langfuse-worker`, ClickHouse, Valkey (Redis-compatible), PostgreSQL (`langfuse` database on the managed cluster), object storage bucket `langfuse-<env>` in the EU.
- Reachable only over VPN (`langfuse.<domain>` resolves to a private address) and from app VMs for trace ingestion.
- Authentication for people: Langfuse sign-in through Keycloak `platform` realm (OIDC, confidential client `langfuse` in `platform-realm.json`, secret only in SOPS) so platform admins use the same MFA account; local sign-up and password sign-in disabled.
- `deploy/compose/compose.ops.yml` runs it with Prometheus, Alertmanager, Loki, Grafana, blackbox-exporter, postgres-exporter, node-exporter and Alloy; only Langfuse (3000), Loki (3100) and Grafana (3001) listen, on the ops VM's private address (`OPS_PRIVATE_IP`); secrets come from the tmpfs env file (`OPS_ENV_FILE`) and `/run/appointments/secrets`.
- Trace content follows SPEC section 12.4: no one-time codes, no `sensitive` fields. In v1 spans carry ids, model names, tokens and cost only, never prompts, replies or message text (SPEC Phase 9 decisions), so no transcript retention applies inside Langfuse; if text is ever added, it must follow the transcript retention of SPEC section 14 (90 days) via Langfuse data retention settings.
- ClickHouse data backed up daily to object storage; loss of Langfuse data does not affect bookings.

---

## 10. Edge: load balancer, reverse proxy and TLS

- **Production:** the provider's managed load balancer terminates TLS (managed certificates for `api.<domain>` and `auth.<domain>`), redirects HTTP to HTTPS, health-checks targets, and forwards `X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`. The API trusts `X-Forwarded-For` only from the load balancer's private addresses (`EDGE_CIDR` in `deploy/env/production.env`, passed to uvicorn as `FORWARDED_ALLOW_IPS`), so per-IP failure tracking and `security_events.source_ip` see the caller, not the edge; on staging only Caddy reaches the api containers (`FORWARDED_ALLOW_IPS=*`; Caddy replaces a client-sent header).
- **Path rules** (load balancer rules, or Caddy on staging): `auth.<domain>` forwards only `/realms/` and `/resources/` (except `/realms/master/`); everything else returns 404.
- **Headers** set by the API (or the edge): `Strict-Transport-Security: max-age=31536000; includeSubDomains`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Content-Security-Policy: default-src 'none'` on JSON responses, `Cache-Control: no-store` on authenticated responses.
- **TLS:** 1.2 minimum, 1.3 preferred; modern cipher suites only.
- **Limits:** request body max 1 MB; per-IP rate limit at the edge in addition to the application's per-key limits (SPEC 10.1).
- **Staging:** Caddy with automatic certificates provides the same rules in `deploy/caddy/Caddyfile` (per-IP limit `EDGE_RATE_LIMIT_PER_MINUTE`, default 1200 requests per minute, through the `caddy-ratelimit` module built into `appointments-caddy`; the pool of `api` containers is health-checked on `/ready`, so a draining container leaves it).
- **Graceful shutdown:** on `SIGTERM` the API's `/ready` returns 503 for 10 s (load balancer drains it), then in-flight requests finish (max 30 s) before exit.

The API exposes two endpoints for this: `/health` (process alive, no dependencies) and `/ready` (database reachable, migrations at head, not draining). `/ready` is added in Phase 0 alongside `/health`. Both are probes, not API errors: `/health` returns 200 `{"status":"ok"}`; `/ready` returns 200 `{"status":"ok"}` or 503 `{"status":"not_ready","reason":"draining"|"database_unreachable"|"migrations_behind"}`. The app wraps the server's `SIGTERM` handler during its lifespan, so draining works with any number of uvicorn workers.

---

## 11. Database migrations and releases

- Migrations run as the one-shot `migrate` service with `app_owner` **before** new application containers start; the app never migrates on startup.
- Migrations follow expand/contract so the previous release keeps working during a rolling deploy:
  1. **Expand** (release N): add nullable columns, new tables, new indexes created `CONCURRENTLY`, backfill in batches.
  2. **Switch** (release N or N+1): code reads and writes the new structure.
  3. **Contract** (release N+1 or later): drop old columns or constraints.
- A migration that cannot be made backward compatible requires a maintenance window, stated in the pull request.
- Every migration has a tested `downgrade` (SPEC definition of done) but production rollback is "roll forward with a fix" unless the runbook says otherwise.
- `alembic upgrade head` must be idempotent and safe to retry.

---

## 12. CI/CD pipeline

GitHub Actions (or equivalent) in `.github/workflows/`:

| Workflow | Trigger | Steps |
| --- | --- | --- |
| `ci.yml` | Every push and pull request | `uv sync` → ruff → mypy → pytest (with testcontainers, without `slow`/`eval`) → coverage gate → `gitleaks` → OpenAPI validation → realm lint (T-P2-44) |
| `nightly.yml` | Daily | Full suite including `slow` → `pip-audit` → `bandit` → Trivy on images → schemathesis against a staging-like container stack |
| `release.yml` | Merge to `main` | Build images (app, keycloak) → SBOM → Trivy (fail on critical/high with a fix available) → push tagged `<sha>` → deploy to staging → smoke tests (T-D-11) → wait for manual approval → deploy to production |
| `deploy` (reusable) | Called by `release.yml` | 1. Decrypt secrets. 2. Apply realm config with `keycloak-config-cli`. 3. Run `migrate` on app-vm-1. 4. Roll app-vm-1: drain, `docker compose pull && up -d`, wait for `/ready`. 5. Same for app-vm-2. 6. Smoke tests. 7. On failure: stop, redeploy previous `<sha>`, alert. |
| `renovate` | Weekly | Dependency and image update pull requests |

Deploys reach VMs over WireGuard from the CI runner (or from a self-hosted runner inside the private network). Production deploys require approval by a second person. The approval is the `production` GitHub environment's required reviewers on the reusable `deploy.yml` job (a job calling a reusable workflow cannot name an environment itself). `scripts/deploy.sh release` records what it deployed in `/opt/appointments/release.env` on every host (sha, images): the next release reads it for the automatic rollback, and `drill.yml` (monthly, `scripts/restore_drill.sh` on the ops VM) uses the deployed images. `nightly.yml` runs every test but `eval` (slow, docker, network, staging and drill on the local stack) and schemathesis against the staging-like stack; staging deploys run the `staging` tests against staging. Renovate (`renovate.json`) opens update pull requests weekly with digests pinned.

---

## 13. Observability and alerting

### 13.1 Signals

| Signal | Source | Store |
| --- | --- | --- |
| Metrics | API `/metrics` (request count, latency histograms, error rate per route), worker `/metrics` (job lag, failures per job type, notification sends per channel and status), Keycloak `:9000/metrics`, node-exporter, PostgreSQL provider metrics | Prometheus (30 days) |

Application metrics (Phase 9, `src/appointments/observability/metrics.py`, Prometheus text format without extra dependencies): API `appointments_http_requests_total{method, route, status}` and `appointments_http_request_duration_seconds{method, route}` (route templates, never raw paths; buckets include 0.3 s and 1 s), `appointments_model_calls_total{node, outcome=ok|unavailable|invalid}`, `appointments_model_escalations_total{node}`, `appointments_notifications_total{channel, status=sent|failed|delivered}` (worker sends and API status callbacks); worker `appointments_worker_rows_total`, `appointments_worker_failures_total`, `appointments_webhook_dead_letters_total`, `appointments_worker_due_lag_seconds{queue=reminders|waitlist_offers}`. Values are per process; each API container runs one uvicorn process (3.2), so one scrape of `:8000/metrics` covers all of the container's requests (checked by T-D-01). Uptime and TLS probes run in blackbox-exporter on the ops VM; `backup_last_success_timestamp_seconds{kind="base"}` is pushed by the backup job (Phase 10). Loki's image has no shell, so its compose healthcheck verifies the configuration and Prometheus scrapes it for liveness.
| Logs | JSON stdout of every container (SPEC: no personal data) | Loki (30 days, chunks in object storage) |
| LLM traces | LangGraph via Langfuse SDK / OpenTelemetry | Langfuse |
| Uptime | External HTTPS probe of `/ready` on `api` and `/realms/customers/.well-known/openid-configuration` on `auth` every minute | Provider uptime checks or Grafana synthetic checks |

### 13.2 Alerts (Alertmanager → email and on-call chat)

| Alert | Condition |
| --- | --- |
| `ApiDown` | Uptime probe failing 2 min |
| `ApiErrorRate` | 5xx > 1% of requests for 5 min |
| `ApiLatency` | p95 of availability or booking routes above SPEC 13 targets for 10 min |
| `JobLag` | Due reminders or waitlist offers older than 2 min |
| `NotificationFailures` | Failed sends > 5% per channel for 15 min |
| `WebhookDeadLetters` | New dead-lettered deliveries |
| `KeycloakDown` | Either node not ready 5 min, or cluster health check failing |
| `KeycloakLoginErrors` | Login error events spike above baseline |
| `DbConnections` | > 80% of `max_connections` |
| `DbReplicationLag` | Standby lag > 60 s |
| `BackupMissing` | No successful base backup in 26 h or WAL archive gap > 10 min |
| `DiskSpace` | Any volume > 80% |
| `CertExpiry` | Certificate expires in < 14 days |
| `ModelErrors` | Model call failures > 5% or escalation rate doubles |

`prometheus.yml` names `example.eu` and the app VMs `app-vm-1`/`app-vm-2`; the deploy renders it per environment (`scripts/render_config.py prometheus`: the domain, and on staging the `api-1`/`api-2`, `worker-1`/`worker-2`, `keycloak-1`/`keycloak-2` containers) and mounts it as `PROMETHEUS_CONFIG`. Alert rules have `promtool` unit tests (T-D-15). Grafana dashboards are provisioned from `deploy/observability/dashboards/` (as code).

---

## 14. Backups and disaster recovery

| Data | Method | Frequency | Retention | Location |
| --- | --- | --- | --- | --- |
| PostgreSQL (all three databases) | Provider PITR (base backups + WAL); if self-hosted, pgBackRest | Continuous WAL, daily base | 30 days | EU object storage, encrypted, different region/zone from primary |
| PostgreSQL logical dump | `pg_dump` of `appointments` and `keycloak` | Daily | 14 days | EU object storage, encrypted |
| ClickHouse (Langfuse) | `clickhouse-backup` | Daily | 14 days | EU object storage |
| Realm config, dashboards, alert rules, compose files | Git | Every change | Forever | Git |
| Secrets | SOPS files in git; age keys in two offline locations | On change | — | Git + offline |

Targets: **RPO 5 min** (WAL archiving), **RTO 1 h** (restore + redeploy). Backups follow the retention rules of SPEC section 14: expired data disappears from backups when those backups age out (maximum 30 days).

Restore drill: monthly automated job restores the latest backup into a scratch database, runs migrations check and the smoke suite against it, then deletes it (T-D-10). Results are recorded.

Full region loss: rebuild from compose files, images in the registry and backups in the second location (runbook R-05).

---

## 15. Scaling and capacity

| Component | How it scales | First trigger |
| --- | --- | --- |
| `api` | Horizontally: more replicas per VM or more app VMs behind the load balancer | CPU > 60% sustained or p95 latency near target |
| `worker` | Horizontally; jobs are safe with multiple workers (`SKIP LOCKED`) | Job lag alert |
| Keycloak | Add nodes; size with Keycloak's sizing guide (section 8) | Login latency or CPU > 60% |
| PostgreSQL | Vertical first; read replica for reporting; PgBouncer when connections run short | CPU > 60%, connections > 70% |
| Langfuse/ClickHouse | Vertical; move to its own VM | Disk or ingestion lag |

Load test (T-D-12 and SPEC T-P10-02) is run on staging before the first production launch and after major changes: baseline per company from SPEC 13 multiplied by the planned number of companies.

---

## 16. Security hardening

- VMs: minimal OS image, automatic security updates, SSH keys only, SSH on private interface, `fail2ban` or provider firewall, CIS-style baseline via a script in `deploy/vm/`.
- Containers: non-root, read-only root filesystem where possible, `no-new-privileges`, dropped Linux capabilities, resource limits, restart policy `unless-stopped`.
- Network: default-deny firewall; only the rules of section 4.
- Data in transit: TLS everywhere outside the private network; TLS to PostgreSQL inside it.
- Data at rest: provider disk encryption; encrypted backups; webhook secrets encrypted at application level (SPEC 13).
- Supply chain: pinned images and dependencies, SBOM per image, Trivy and `pip-audit` gates, signed commits on `main` recommended. Images we build apply the OS security updates of their base at build time (the digest pins the result). Trivy exceptions live only in `deploy/security/trivyignore.yaml`: a finding upstream has not fixed in a usable release, with the exact path, the reason, the date added and an expiry at most 90 days later (Trivy ignores expired entries, so T-D-02 fails again); the Caddy, backup and Keycloak images are scanned like the app image.
- Access: VPN + MFA for all humans; least-privilege database roles; production access logged; break-glass procedure (runbook R-08).
- GDPR: data-processing agreements with the cloud provider, Twilio, Brevo and the model provider; records of processing; all processing in the EU.

---

## 17. Runbooks

Each runbook lives in `docs/runbooks/` and is linked from the matching alert.

| Id | Runbook |
| --- | --- |
| R-01 | First deployment of a new environment (VMs, network, database, secrets, realms, first platform admin) |
| R-02 | Keycloak bootstrap admin replacement and admin console access |
| R-03 | Normal release, and rollback to a previous image |
| R-04 | Restore PostgreSQL to a point in time |
| R-05 | Full rebuild in another location |
| R-06 | Webhook dead letters and notification failures |
| R-07 | Secret rotation (database, Keycloak clients, Twilio, Brevo, model provider, webhook encryption key, age keys) |
| R-08 | Break-glass access and incident response, including leaked API key handling |
| R-09 | Keycloak upgrade |
| R-10 | Suspending a company at the platform level and data export/erasure requests |

---

## 18. Repository layout additions

```
deploy/
├── docker/
│   ├── app.Dockerfile
│   ├── keycloak.Dockerfile
│   ├── caddy.Dockerfile         # staging edge: Caddy + caddy-ratelimit
│   └── backup.Dockerfile        # pg_dump + rclone (backup job, restore drill)
├── compose/
│   ├── compose.dev.yml
│   ├── compose.staging.yml
│   ├── compose.app.yml          # production app VMs: api, worker, keycloak, alloy, node-exporter
│   ├── compose.ops.yml          # ops VM: langfuse stack, prometheus, loki, grafana, alertmanager, backup
│   ├── compose.ops.staging.yml  # staging: ops stack joins the staging network
│   └── compose.migrate.yml      # one-shot migrate service
├── caddy/Caddyfile              # staging and local TLS
├── keycloak/                    # realm files (SPEC 10.4)
├── observability/
│   ├── prometheus.yml
│   ├── alerts.yml + alerts_test.yml
│   ├── alertmanager.yml, blackbox.yml
│   ├── loki.yml, alloy.alloy    # Grafana Alloy ships container logs (promtail is end-of-life)
│   ├── grafana/provisioning/    # datasources and dashboard provider
│   └── dashboards/*.json
├── secrets/                     # *.sops.yaml per environment
├── env/                         # non-secret settings per environment (staging.env, production.env)
├── postgres/                    # init-staging.sh, provision_roles.sh (role logins)
├── backup/backup.sh             # daily logical backup (backup image)
├── security/trivyignore.yaml    # expiring Trivy exceptions (T-D-02)
├── load/baseline.js             # k6 load test (T-P10-02)
└── vm/bootstrap.sh              # VM bootstrap and hardening
.github/workflows/               # ci.yml, nightly.yml, release.yml, deploy.yml, drill.yml
renovate.json                    # weekly dependency and image updates
scripts/
├── deploy.sh                    # release pipeline and rolling restarts (T-D-12)
├── render_config.py             # per-role env files, realm files, prometheus.yml
├── smoke_test.py                # T-D-11
└── restore_drill.sh             # T-D-10
docs/
├── deployment-guide.md          # EU hosting guide
├── environment.md               # environment variable reference
└── runbooks/                    # R-01 … R-10
```

---

## 19. Verification tests

### 19.1 Tests

Deployment tests live in `tests/deploy/` (Python/pytest where possible, shell where necessary) and run in CI unless marked `staging` (run by the release pipeline against staging) or `drill` (scheduled). Tests that build or run images are marked `docker` and run in the `deploy-checks` job of `ci.yml`.

| Test | Behaviour |
| --- | --- |
| T-D-01 | App image builds; runs as non-root; root filesystem read-only; no secrets or `.env` in layers (inspect image history and filesystem) |
| T-D-02 | Trivy reports no critical or high vulnerabilities with an available fix in app and Keycloak images |
| T-D-03 | `docker compose config` succeeds for every compose file; every long-running service has a healthcheck, resource limits, restart policy, pinned image digest, and no published ports except those in section 4 |
| T-D-04 | `migrate` is idempotent (run twice, second run is a no-op); `app_api`, `app_jobs`, `app_platform` cannot run DDL; `app_platform` cannot read tenant tables |
| T-D-05 | `/health` returns 200 without a database; `/ready` returns 503 when the database is unreachable, when migrations are behind, and during drain after `SIGTERM` |
| T-D-06 | `keycloak-config-cli` applies the realm files to a Keycloak container; a second run reports no changes; manually added drift is reverted |
| T-D-07 | Through the staging edge: `auth` serves `/realms/customers/.well-known/openid-configuration`; `/admin/` and `/realms/master/` return 404; port 9000 and `/metrics` are not reachable from outside (`staging`) |
| T-D-08 | HTTP redirects to HTTPS; HSTS present; TLS 1.0/1.1 rejected (`staging`) |
| T-D-09 | API responses carry the security headers of section 10; authenticated responses are `no-store` |
| T-D-10 | Restore drill restores the latest backup to a scratch database, passes the migrations check and the smoke suite (`drill`) |
| T-D-11 | Smoke suite on staging: health and ready; OIDC discovery; token for a test user in `test-realm`; create a hold and a booking for a synthetic company with an API key; cancel it; reminder row created (`staging`) |
| T-D-12 | Rolling deploy under load (smoke traffic running): no failed bookings and < 0.1% failed requests (`staging`) |
| T-D-13 | `gitleaks` finds no plaintext secrets; every file in `deploy/secrets/` is SOPS-encrypted |
| T-D-14 | Two worker containers against one database send each due reminder once (deployment-level re-run of SPEC T-P5-07) (`staging`) |
| T-D-15 | `promtool test rules` passes for every alert in section 13.2 |
| T-D-16 | Collected logs from a smoke run contain no phone numbers, emails, tokens or message text (`staging`) |
| T-D-17 | Both Keycloak nodes report the cluster health check `UP`; stopping one node keeps logins working (`staging`) |
| T-D-18 | A conversation turn on staging produces a Langfuse trace with one span per graph node (`staging`) |
| T-D-19 | The app refuses to start in `production` with the direct Anthropic provider, a missing required variable, or a non-HTTPS issuer |
| T-D-20 | External uptime probes exist for `api` and `auth`; `CertExpiry` and `BackupMissing` alerts are wired (configuration test) |

### 19.2 When each part is built

| SPEC phase | Deployment work | Tests |
| --- | --- | --- |
| Phase 0 | `app.Dockerfile`, `compose.dev.yml` with Postgres, `/health` and `/ready`, `ci.yml`, `gitleaks` | T-D-01, T-D-05, T-D-13 |
| Phase 1 | Database roles created by migrations | T-D-04 |
| Phase 2 | Keycloak in `compose.dev.yml`, realm files, `keycloak-config-cli` | T-D-06 |
| Phase 5 | Worker container in compose files | — |
| Phase 9 | `compose.ops.yml` (Langfuse, Prometheus, Loki, Grafana, Alertmanager), alert rules, dashboards | T-D-15, T-D-18 (local stack) |
| Phase 10 | Staging and production compose files, Keycloak image, edge rules, `release.yml` and `deploy`, backups, runbooks | T-D-02, T-D-03, T-D-07–12, T-D-14, T-D-16, T-D-17, T-D-19, T-D-20 |

---

## 20. Out of scope

- Kubernetes manifests (section 3.4 describes the later variant).
- Multi-region active-active operation; v1 is one region with off-site backups.
- GPU hosting for self-hosted models; Ollama is used only if a GPU VM is added later.
- A web UI deployment (no UI in v1).
