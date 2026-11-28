# Appointment System

Multi-tenant appointment platform: a Web API (FastAPI + PostgreSQL 16 + LangGraph).
Behaviour is specified in [`SPEC.md`](SPEC.md), operations in [`DEPLOYMENT.md`](DEPLOYMENT.md),
working rules in [`AGENTS.md`](AGENTS.md).

## Quick start (local)

```bash
uv sync                                   # install (Python 3.12)
docker compose up -d postgres keycloak    # PostgreSQL 16 on 127.0.0.1:5432, Keycloak on 127.0.0.1:8080 (admin/admin, local only)
docker compose --profile config run --rm keycloak-config   # re-apply deploy/keycloak/*-realm.json (keycloak-config-cli)
export DATABASE_URL=postgresql+asyncpg://appointments:appointments@localhost:5432/appointments
uv run alembic upgrade head               # migrate (the app never migrates on startup)
uv run uvicorn appointments.main:app --reload
curl localhost:8000/health                # {"status":"ok"}
curl localhost:8000/ready                 # 200 when the database is reachable and at head
```

### Manual testing (local scripts)

```bash
scripts/local_up.sh        # containers, migrations, test company + admin (test realm), API in background; prints all settings
. .local/env.sh            # TOKEN for admin@acme-clinic.test (valid 5 min; source again to refresh), API, COMPANY_ID
scripts/local_demo.sh      # resources, a service, opening hours; then availability -> hold -> book -> cancel
scripts/local_chat.sh      # chat with the assistant as a client (number = quick reply, /quit)
scripts/local_up.sh stop   # stop the API (down: also the containers)
```

Free-text chat needs a model: `export ANTHROPIC_API_KEY=...` before `local_up.sh`, then run
`local_demo.sh` (or `CHAT_MODEL=ollama:llama3.1@http://localhost:11434 scripts/local_demo.sh`).
State lives in `.local/` (git-ignored). Test data only.

## Commands

```bash
uv run pytest                             # all tests except eval (testcontainers starts its own Postgres)
uv run pytest -m "not slow"               # fast loop
uv run pytest -m docker                   # deployment tests that build or run images
uv run pytest -m slow                     # slow tests, e.g. T-P2-43 against a real Keycloak container
uv run appointments reencrypt-webhook-secrets  # after a webhook key rotation (R-07; DATABASE_URL as app_jobs)
uv run pytest tests/deploy/test_compose_up.py   # T-P10-04: local staging-like stack (KEEP_STAGING_STACK=1 keeps it)
uv run pytest -m staging                  # staging tests (local stack, or real staging with STAGING_API_URL); LOAD_COMPANIES/LOAD_DURATION for T-P10-02
uv run pytest -m drill                    # restore drill T-D-10 (local stack)
uv run pytest -m network                  # needs the internet: pip-audit (T-P10-03), Trivy (T-D-02); nightly
uv run bandit -r src -c pyproject.toml    # source security scan (T-P10-03)
uv run pytest -m eval                     # opt-in real model evaluations, never in CI
uv run pytest --cov=src --cov-report=term-missing
uv run ruff check . && uv run ruff format --check .
uv run mypy src tests alembic scripts     # strict
uv run python scripts/export_openapi.py openapi.json   # generate + validate OpenAPI 3.1
uv run python scripts/render_config.py realms --env staging --domain staging.example.eu --out /tmp/realms   # per-environment realm files (also: env, prometheus)
docker build -f deploy/docker/app.Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) -t appointments:dev .
docker compose --profile langfuse up -d   # local Langfuse on 127.0.0.1:3000 (LANGFUSE_PORT)
docker compose --profile mail up -d mailpit   # local mail catcher, UI on 127.0.0.1:8025
docker run --rm -v "$PWD/deploy/observability:/etc/prometheus:ro" --entrypoint promtool \
  prom/prometheus:v3.16.0 test rules /etc/prometheus/alerts_test.yml   # alert unit tests (T-D-15)
```

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | — (required) | `postgresql+asyncpg://…` connection for the API and Alembic |
| `APP_ENV` | `local` | `local`, `ci`, `staging`, `production`. `production` refuses to start without `DATABASE_URL`, `PLATFORM_DATABASE_URL`, both issuers, `KEYCLOAK_ADMIN_CLIENT_SECRET`, `WEBHOOK_SECRET_ENCRYPTION_KEY` and `PUBLIC_BASE_URL`, with non-HTTPS issuers or base URL, or with `ANTHROPIC_API_KEY`; it also blocks the registry provider `anthropic` (T-D-19) |
| `LOG_LEVEL` | `INFO` | Root log level; logs are JSON on stdout |
| `SHUTDOWN_DRAIN_SECONDS` | `10` | After SIGTERM, `/ready` answers 503 this long before shutdown starts |
| `OIDC_PLATFORM_ISSUER` | `http://localhost:8080/realms/platform` | Exact `iss` of platform admin tokens (HTTPS outside `local`) |
| `OIDC_CUSTOMERS_ISSUER` | `http://localhost:8080/realms/customers` | Exact `iss` of company user tokens |
| `OIDC_AUDIENCE` | `appointments-api` | Required entry in `aud` |
| `OIDC_ALLOWED_ALGS` | `RS256,ES256` | Accepted token algorithms; asymmetric only (`none`/`HS*` refused at startup) |
| `OIDC_PLATFORM_CLIENTS` | `platform-console,appointments-cli` | Accepted `azp` values in the platform realm |
| `OIDC_CUSTOMERS_CLIENTS` | `admin-console,appointments-cli` | Accepted `azp` values in the customers realm |
| `PLATFORM_DATABASE_URL` | `DATABASE_URL` | Connection as `app_platform` for `/v1/platform/*` (set it outside `local`) |
| `KEYCLOAK_ADMIN_URL` | `http://localhost:8080` | Keycloak base URL for the admin API (private network) |
| `KEYCLOAK_ADMIN_CLIENT_ID` | `appointments-admin` | Service-account client in both realms |
| `KEYCLOAK_ADMIN_CLIENT_SECRET` | — | Its secret (SOPS); realm names come from the issuers |
| `API_KEY_RATE_LIMIT_PER_MINUTE` | `600` | Requests per minute per secret key (per API process) |
| `PUBLISHABLE_KEY_RATE_LIMIT_PER_MINUTE` | `60` | Requests per minute per publishable key (per API process) |
| `WEBHOOK_SECRET_ENCRYPTION_KEY` | — | Base64 of 32 random bytes (`openssl rand -base64 32`); encrypts webhook signing secrets. Without it webhook endpoints cannot be created |
| `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` | — | Only during a key rotation (runbook R-07): the old key, used to decrypt; `appointments reencrypt-webhook-secrets` moves every secret to the current key |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Public API URL used for links in client messages (`{{cancel_link}}`, `{{reschedule_link}}`) |
| `WORKER_POLL_SECONDS` | `5` | How long the worker sleeps when no job has due rows |
| `WORKER_METRICS_PORT` | `9100` | Worker's plain-text `/metrics` (container healthcheck); `0` turns it off |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `TWILIO_SMS_FROM` | — | WhatsApp and SMS through Twilio once all four are set; the auth token also verifies `/v1/inbound/twilio/*` |
| `BREVO_API_KEY`, `EMAIL_FROM` | — | Email through Brevo once both are set |
| `BREVO_WEBHOOK_TOKEN` | — | Bearer token Brevo sends to `/v1/inbound/brevo/events` |
| `ANTHROPIC_API_KEY` | — | Models with provider `anthropic` (development, test data only); setting it with `APP_ENV=production` stops the app from starting |
| `OPENAI_API_KEY` | — | Models with provider `openai_compatible` (Mistral, vLLM …; the URL is the registry `base_url`) |
| `AWS_REGION` (+ AWS default credentials) | — | Models with provider `bedrock` (an EU region) |
| `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` (+ Google default credentials) | — | Models with provider `vertex` (an EU location) |
| `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | — | Conversation traces to Langfuse over OpenTelemetry (`<host>/api/public/otel`); any empty → no traces |
| `LANGFUSE_PORT` | `3000` | Compose only: host port of the local Langfuse web UI and OTLP endpoint |
| `T_D_18_LANGFUSE_URL` | — | Test only: run T-D-18 against an already running local Langfuse instead of starting one |
| `EVAL_MODELS` | `anthropic:claude-haiku-5-5` | `-m eval` only: models to evaluate, `provider:model[@base_url]`, comma separated |

Signing keys are fetched from `<issuer>/protocol/openid-connect/certs` and cached for 10 minutes.
Which model each conversation node uses comes from the model registry (`/v1/model-registry`,
global rows plus company overrides, cached 60 s); the provider credentials above are read by the
LangChain clients. A node without a registry row has no model and the conversation degrades
(no answer from the model, escalation, or the fixed texts). With the `LANGFUSE_*` variables set,
each conversation turn is one Langfuse trace with a span per graph node (model, tokens, cost
from `src/appointments/observability/model_prices.json`; no message text).
Until the Twilio and Brevo adapters are configured, every send fails and is logged without details.

## Operations endpoints

- `GET /metrics` → Prometheus text (requests and latency per route template, model calls and
  escalations, notification statuses); private, never routed by the edge. The worker serves its
  own on `WORKER_METRICS_PORT` (jobs, notification sends, dead letters, due lag).
- `GET /health` → 200 `{"status":"ok"}`; process alive, no dependencies.
- `GET /ready` → 200 `{"status":"ok"}`, or 503 `{"status":"not_ready","reason":…}` with reason
  `draining`, `database_unreachable` or `migrations_behind`.
- Every response carries `X-Request-ID` (a valid incoming value is reused); errors are
  `application/problem+json` (RFC 9457) with a `code` from SPEC.md 10.3.

## Authentication

`Authorization: Bearer <credential>`: a Keycloak access token (people) or an API key starting with
`apk_` (API clients); see SPEC.md 10.4. `GET /v1/me` shows the resolved principal. Realm exports live
in `deploy/keycloak/` (`platform-realm.json`, `customers-realm.json`, and `test-realm.json` for local
and CI use only); `tests/deploy/test_realm_lint.py` lints them.

## Admin CLI

```bash
uv run appointments bootstrap-platform-admin --email ops@example.eu               # first platform admin (no-op if one exists)
uv run appointments bootstrap-platform-admin --email ops2@example.eu --additional  # break-glass second admin
```

Needs `KEYCLOAK_ADMIN_URL`, `KEYCLOAK_ADMIN_CLIENT_SECRET` and the issuers; not the database. The new admin gets
*update password* and *configure OTP* as required actions by email.

## Worker

```bash
uv run appointments worker          # polls due reminders and queued notifications until SIGTERM
uv run appointments worker --once   # one pass over every job, then exit
```

```bash
docker compose --profile worker up -d --build worker   # the worker as a container (local stack)
```

Jobs per pass: waitlist offer timeouts, idle conversation sessions, expired holds, confirmation deadlines, reminders,
daily agenda (18:00 company time), waitlist entry expiry, notifications, webhook deliveries,
retention (SPEC 14: once per company per local night from 03:00; transcripts, old appointments
anonymised, waitlist entries, notifications, audit log, security events, inactive clients erased).
`DATABASE_URL` must connect as `app_jobs` (BYPASSRLS); jobs claim rows with
`FOR UPDATE SKIP LOCKED` (waitlist offers lock their slot first), so several workers can run at once. Notifications are queued in the
transaction that causes them (an outbox) and sent by the worker with the fallback of SPEC 9.

## GDPR

`GET /v1/clients/{id}/export` returns everything held about a client; `POST /v1/clients/{id}/erasure`
erases it at once (future appointments cancelled, history anonymised, personal data deleted) and
answers the same result when repeated. Both need an `admin` user token (API keys get 403).

## Provider callbacks

`POST /v1/inbound/twilio/messages` and `/v1/inbound/twilio/status` (verified by
`X-Twilio-Signature` over `PUBLIC_BASE_URL` + path) and `POST /v1/inbound/brevo/events`
(`Authorization: Bearer $BREVO_WEBHOOK_TOKEN`) answer 204, or 403 when the proof is wrong
or the secret unset. Point Twilio's messaging webhook and Brevo's transactional webhook there.
Inbound WhatsApp/SMS messages answer reminders and waitlist offers, or start/continue a
conversation in the company where the phone is a known client (latest activity); replies go
back on the same channel with quick replies numbered.

## Database

Migrations create the full schema (SPEC 11), row-level security and the roles `app_api`,
`app_jobs` (BYPASSRLS), `app_platform` and `app_readonly` as `NOLOGIN` (DEPLOYMENT.md 7.2).
Provisioning grants `LOGIN` and passwords outside git, e.g. `ALTER ROLE app_api LOGIN PASSWORD '…'`.
The API must connect as `app_api` (not the owner) for row-level security to apply.
Migration `0005` adds `SECURITY DEFINER` auth lookups (executable only by `app_api`) and `idempotency_keys`;
`0006` lets the key lookup return `last_used_at` (updated at most once a minute);
`0007` adds `client_tokens` (hashed client tokens issued after a one-time code, SPEC BR-07).
`0011` lets waitlist offers name their slot and go out without a hold (`waitlist_first` off).
`0012` orders conversation transcripts (`messages.seq`); `0013` adds the LangGraph checkpoint
tables in schema `langgraph` (granted to `app_api` and `app_jobs`); `0014` adds the inbound
conversation lookups (open session, open waitlist offers, client's company by phone); `0015`
adds `appointments.anonymised_at`, `companies.retention_run_on` and `client_erasures` (GDPR, SPEC 14).

## Conversation

`POST /v1/sessions` (scope `conversation`) starts a booking conversation and returns a `SessionTurn`:
the assistant's messages, quick replies (services, resources, slots, confirm/change, waitlist),
slots with fee and time zone, the summary to confirm, and the booked appointment. Answer with
`POST /v1/sessions/{id}/messages` (`{text}` or `{quick_reply_id}`); `GET /v1/sessions/{id}` (also
`staff`) returns the transcript; `POST /v1/sessions/{id}/close` releases the session's holds.
The graph (`src/appointments/conversation/`) is checkpointed per session thread in PostgreSQL
(`DATABASE_URL`, schema `langgraph`). Send `X-Client-Token` when starting to let a verified client
see and reschedule an existing appointment. Idle sessions expire after `session_idle_minutes`
(worker job `sessions`); three unrecognised messages or the turn limit hand the session to staff.

Model evaluations (opt-in, real models, test data only, never in CI):

```bash
EVAL_MODELS="anthropic:claude-haiku-5-5,ollama:llama3.1@http://localhost:11434" uv run pytest -m eval -s
```

Reports go to `tests/eval/reports/`; prices per million tokens to `tests/eval/prices.json`.

Until Phase 5 adds the Twilio and Brevo adapters, the API runs with unconfigured messaging and
email adapters that refuse every send, so one-time codes are not delivered outside tests.

## Container image

`deploy/docker/app.Dockerfile` builds one image for api, worker, migrate and CLI: non-root (uid 10001),
runs with a read-only root filesystem (`--read-only --tmpfs /tmp`), pinned base images, OCI labels.
Default command: `uvicorn` with one process (scale by running more containers, so `/metrics` covers the whole container) and a 30 s graceful shutdown.

## Observability

Local traces (T-P9-06, manual check):

```bash
docker compose --profile langfuse up -d --wait langfuse-web langfuse-worker
export LANGFUSE_HOST=http://localhost:3000 LANGFUSE_PUBLIC_KEY=pk-lf-local LANGFUSE_SECRET_KEY=sk-lf-local
uv run uvicorn appointments.main:app --reload   # with DATABASE_URL etc. as in Quick start
# start a session and send one message (POST /v1/sessions, POST /v1/sessions/{id}/messages)
```

Open http://localhost:3000, sign in as `dev@example.eu` / `langfuse-local` (local only), project
*appointments* → Traces: each turn is a `conversation_turn` trace in the session, with one span
per graph node; nodes that called a model are generations with model, tokens and cost. No
message text appears. `uv run pytest tests/deploy/test_langfuse_trace.py -m docker` (T-D-18)
automates the same check; Langfuse needs a few GB of free Docker disk (its MinIO refuses
writes when the disk is nearly full).

Production ops VM: `deploy/compose/compose.ops.yml` (Langfuse, Prometheus, Alertmanager, Loki,
Grafana, exporters, Alloy) with the configuration in `deploy/observability/`: `alerts.yml`
(every alert of DEPLOYMENT.md 13.2, unit-tested in `alerts_test.yml`), `prometheus.yml`,
`alertmanager.yml`, `blackbox.yml`, `loki.yml`, `alloy.alloy`, Grafana provisioning and
dashboards.

## Secrets

Only SOPS-encrypted `deploy/secrets/<env>.sops.yaml` files; CI runs gitleaks on the full history.

## Deployment

- [`docs/deployment-guide.md`](docs/deployment-guide.md): EU hosting, topology, releases, operations.
- [`docs/environment.md`](docs/environment.md): every environment variable (app, compose, scripts, tests).
- [`docs/runbooks/`](docs/runbooks/README.md): R-01 … R-10, linked from the alerts.
- Images: `deploy/docker/` (app, keycloak, caddy, backup); compose files: `deploy/compose/`
  (`compose.app.yml`, `compose.migrate.yml`, `compose.staging.yml`, `compose.ops.yml`,
  `compose.ops.staging.yml`); per-environment settings: `deploy/env/`.
- `scripts/deploy.sh release <env> <sha>` deploys a release; `scripts/smoke_test.py` is the
  smoke suite; `scripts/restore_drill.sh` the restore drill; `deploy/load/baseline.js` the
  k6 load test; `deploy/vm/bootstrap.sh` prepares a VM.
