# Environment variable reference

Every variable the system reads, by consumer. Secrets come only from the SOPS files
(`deploy/secrets/<env>.sops.yaml`), rendered per role onto tmpfs by
`scripts/render_config.py env` (DEPLOYMENT.md 6.3). Non-secret per-environment values live in
`deploy/env/<env>.env`. `tests/deploy/test_documentation.py` fails when a variable is used
but missing here.

## Application (`api`, `worker`, CLI; `src/appointments/config.py`)

| Variable | Default | Secret | Read by | Meaning |
| --- | --- | --- | --- | --- |
| `APP_ENV` | `local` | no | api, worker | `local`, `ci`, `staging`, `production`. `production` refuses to start without its required variables, with a non-HTTPS issuer or base URL, or with `ANTHROPIC_API_KEY`, and blocks the registry provider `anthropic` (T-D-19) |
| `DATABASE_URL` | — (required) | yes | api (`app_api`), worker (`app_jobs`), migrate (`app_owner`) | `postgresql+asyncpg://…`; one value per role (DEPLOYMENT.md 7.2) |
| `PLATFORM_DATABASE_URL` | `DATABASE_URL` | yes | api | `app_platform` connection for `/v1/platform/*`; required in production |
| `LOG_LEVEL` | `INFO` | no | api, worker | JSON logs on stdout; never personal data at INFO or above |
| `SHUTDOWN_DRAIN_SECONDS` | `10` | no | api | After SIGTERM `/ready` answers 503 this long (the edge drains the container) |
| `OIDC_PLATFORM_ISSUER` | `http://localhost:8080/realms/platform` | no | api | Exact `iss` of platform tokens; HTTPS and required in production |
| `OIDC_CUSTOMERS_ISSUER` | `http://localhost:8080/realms/customers` | no | api | Exact `iss` of company user tokens; HTTPS and required in production |
| `OIDC_AUDIENCE` | `appointments-api` | no | api | Required `aud` entry |
| `OIDC_ALLOWED_ALGS` | `RS256,ES256` | no | api | Asymmetric algorithms only |
| `OIDC_PLATFORM_CLIENTS` | `platform-console,appointments-cli` | no | api | Accepted `azp` in the platform realm |
| `OIDC_CUSTOMERS_CLIENTS` | `admin-console,appointments-cli` | no | api | Accepted `azp` in the customers realm |
| `KEYCLOAK_ADMIN_URL` | `http://localhost:8080` | no | api, CLI | Keycloak base URL for the admin API (private network) |
| `KEYCLOAK_ADMIN_CLIENT_ID` | `appointments-admin` | no | api, CLI | Service-account client in both realms |
| `KEYCLOAK_ADMIN_CLIENT_SECRET` | — | yes | api, CLI | Its secret; required in production (not given to the worker) |
| `API_KEY_RATE_LIMIT_PER_MINUTE` | `600` | no | api | Requests per minute per secret key, per API process |
| `PUBLISHABLE_KEY_RATE_LIMIT_PER_MINUTE` | `60` | no | api | The same for publishable keys |
| `WEBHOOK_SECRET_ENCRYPTION_KEY` | — | yes | api, worker | Base64 of 32 bytes; encrypts webhook signing secrets; required in production |
| `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` | — | yes | api, worker, CLI | Only during a key rotation (R-07): the old key, decrypt only |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | no | api, worker | Public API URL (links in messages; the URL Twilio signs); HTTPS and required in production |
| `WORKER_POLL_SECONDS` | `5` | no | worker | Sleep when no job has due rows |
| `WORKER_METRICS_PORT` | `9100` | no | worker | Plain-text `/metrics` (healthcheck, Prometheus); `0` turns it off |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `TWILIO_SMS_FROM` | — | token | api, worker | WhatsApp and SMS once all four are set; the token verifies `/v1/inbound/twilio/*` |
| `BREVO_API_KEY`, `EMAIL_FROM` | — | key | worker | Email through Brevo once both are set |
| `BREVO_WEBHOOK_TOKEN` | — | yes | api | Bearer token of `/v1/inbound/brevo/events` |
| `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | — | secret key | api | Conversation traces over OTLP; any empty → none |
| `ANTHROPIC_API_KEY` | — | yes | api (LangChain) | Provider `anthropic`, development and staging with test data only; refused in production |

Model providers read their standard variables through LangChain: `OPENAI_API_KEY`
(`openai_compatible`), `AWS_REGION` and AWS credentials (`bedrock`), `GOOGLE_CLOUD_PROJECT`,
`GOOGLE_CLOUD_LOCATION` and Google credentials (`vertex`). `EVAL_MODELS` is read by
`pytest -m eval` only. `CHAT_MODEL` (`provider:model[@base_url]`) is read by
`scripts/local_demo.sh` only: it registers that model for every conversation node (default
`anthropic:claude-haiku-5-5` when `ANTHROPIC_API_KEY` is set, otherwise none).

## Compose files and the Caddyfile (`deploy/compose/`, `deploy/caddy/`)

| Variable | Where | Meaning |
| --- | --- | --- |
| `DOMAIN` | app, staging, Caddyfile | `api.<domain>`, `auth.<domain>`; from `deploy/env/<env>.env` |
| `APP_IMAGE`, `KEYCLOAK_IMAGE`, `CADDY_IMAGE`, `BACKUP_IMAGE` | app, migrate, staging, ops | Images of the release, by digest (`registry/name:tag@sha256:…`); required |
| `APP_PRIVATE_IP` | app | The app VM's private address; every port binds to it (DEPLOYMENT.md 4) |
| `EDGE_CIDR` | app | The load balancer's private addresses (IPs or CIDRs, comma separated; `deploy/env/production.env`); the api's `FORWARDED_ALLOW_IPS` |
| `FORWARDED_ALLOW_IPS` | app, staging (api) | Read by uvicorn: proxies whose `X-Forwarded-For` gives the client address (rate limits, `security_events.source_ip`); production `EDGE_CIDR`, staging `*` (only Caddy reaches the api) |
| `OPS_PRIVATE_IP` | app, ops | The ops VM's private address (Langfuse, Loki, Grafana listen there) |
| `OPS_ENV_FILE` | ops | Rendered `ops.env` (Langfuse, Grafana, Loki secrets); default `/run/appointments/ops.env` |
| `SECRETS_DIR` | app, migrate, staging, ops | Directory of the per-role env files; default `/run/appointments` |
| `REALMS_DIR` | staging | Realm files rendered for the environment (`render_config.py realms`) |
| `PROMETHEUS_CONFIG` | ops | Rendered `prometheus.yml` (`render_config.py prometheus`) |
| `LANGFUSE_HOST` | staging | Passed to the API (traces) |
| `LANGFUSE_PORT` | dev | Local Langfuse port, default `3000` |
| `CADDY_TLS` | staging, Caddyfile | ACME account email on staging; `internal` for a local stack |
| `EDGE_HTTP_PORT`, `EDGE_HTTPS_PORT` | staging | Host ports of the edge, default 80 and 443 (tests: 18080, 18443) |
| `EDGE_RATE_LIMIT_PER_MINUTE` | staging, Caddyfile | Per-IP limit at the edge, default 1200 |
| `BACKUP_AT` | ops | Daily backup time, UTC `HH:MM`, default `02:30` |
| `BACKUP_KINDS` | ops | Metric kinds written after a backup: `logical` (production), `logical,base` (staging) |
| `APP_ENV`, `LOG_LEVEL` | app, staging | As above |

## Deployment, backup and drill scripts (`scripts/`, `deploy/backup/`)

| Variable | Script | Meaning |
| --- | --- | --- |
| `COMPOSE_CMD` | `deploy.sh roll` | Compose command line to use instead of SSH to the host (tests) |
| `ROLL_HOST` | `deploy.sh roll` | Host whose services are rolled (set by `release`) |
| `HEALTH_TIMEOUT` | `deploy.sh` | Seconds to wait for a rolled container, default 300 |
| `EDGE_REJOIN_SECONDS` | `deploy.sh` | Pause after an api container is ready, so the edge takes it back, default 4 |
| `PREVIOUS_SHA`, `PREVIOUS_APP_IMAGE`, `PREVIOUS_KEYCLOAK_IMAGE` | `deploy.sh release` | Release to redeploy on failure; default: the hosts' `release.env` |
| `BACKUP_DATABASES` | `backup.sh` | Databases dumped, default `appointments keycloak` |
| `BACKUP_PREFIX` | `backup.sh` | Path prefix in the remote, default `backups` |
| `BACKUP_RETENTION_DAYS` | `backup.sh` | Dumps older than this are deleted, default 14 |
| `BASE_BACKUP_TIMESTAMP_CMD` | `backup.sh` | Production: command printing the epoch of the provider's latest base backup (`kind="base"`) |
| `TEXTFILE_DIR` | `backup.sh`, `restore_drill.sh` | node-exporter textfile directory for the metrics |
| `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`, `PGSSLMODE`, `PGSSLROOTCERT` | backup, drill, `provision_roles.sh` | libpq connection (secrets in `backup.env` / `db_roles.env`) |
| `RCLONE_CONFIG_BACKUP_*` | `backup.sh` | The `backup` rclone remote: a crypt remote over EU object storage (secrets) |
| `APP_API_PASSWORD`, `APP_JOBS_PASSWORD`, `APP_PLATFORM_PASSWORD`, `APP_READONLY_PASSWORD` | `provision_roles.sh`, drill | Role passwords (`db_roles.env`, `drill.env`) |
| `APP_OWNER_PASSWORD`, `KEYCLOAK_DB_PASSWORD`, `POSTGRES_PASSWORD` | staging PostgreSQL init, drill | Staging container database (`postgres.env`); drill needs the owner's |
| `DRILL_NETWORK`, `DRILL_DB_HOST` | `restore_drill.sh` | Docker network and database host of the drill (`deploy/env/<env>.env`) |
| `BACKUP_ENV_FILE`, `DRILL_ENV_FILE` | `restore_drill.sh` | The backup job's env file; the drill's (owner, api, readonly passwords, smoke key) |
| `BACKUP_STORE_VOLUME` | `restore_drill.sh` | Optional extra volume for the backup container (tests: a local remote) |
| `DRILL_ID` | `restore_drill.sh` | Optional suffix of the scratch names |

## Smoke suite (`scripts/smoke_test.py`, T-D-11)

| Variable | Meaning |
| --- | --- |
| `SMOKE_API_URL`, `SMOKE_AUTH_URL` | `https://api.<domain>`, `https://auth.<domain>` |
| `SMOKE_CONNECT` | Optional `host:port` to connect to instead of DNS; Host and SNI stay the URL's |
| `SMOKE_CA_FILE` | Optional CA bundle (internal TLS of a local stack) |
| `SMOKE_API_KEY` | The synthetic company's key (admin, booking, staff, conversation; secret) |
| `SMOKE_TEST_USER`, `SMOKE_TEST_PASSWORD` | Test-realm user (staging only) |
| `SMOKE_READONLY_DATABASE_URL` | `postgresql://app_readonly:…` for `reminder_counts` (secret) |
| `SMOKE_SKIP` | Checks to skip, comma separated (`token` in production) |

## Tests (`tests/deploy/`)

| Variable | Meaning |
| --- | --- |
| `STAGING_API_URL`, `STAGING_AUTH_URL` | Run the `staging` tests against real staging instead of the local stack |
| `STAGING_DOCKER_HOST` | Docker host of staging (e.g. `ssh://deploy@staging-vm`) for container control |
| `STAGING_LOKI_URL` | Loki on staging (VPN) for T-D-16's collected logs |
| `KEEP_STAGING_STACK` | `1` keeps the local staging-like stack after the run |
| `LOAD_COMPANIES`, `LOAD_DURATION` | T-P10-02: planned number of companies (default 1) and length (default `2m`) |
| `T_D_18_LANGFUSE_URL` | T-D-18: reuse a running local Langfuse |
