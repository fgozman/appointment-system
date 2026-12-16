# Appointment System

A multi-tenant appointment platform. Clients book time slots for a company's services, either
through a conversation (WhatsApp, SMS or any chat built on the API) or through plain API calls.
The system sends reminders and asks clients to confirm, and handles cancellations, reschedules
and a waitlist. Staff get an inbox for conversations that need a person.

Each company configures its own services, resources, opening hours and policies, so the same
system serves restaurants, hotels, clinics and public offices.

Version 1 is a **Web API only**, built with FastAPI, PostgreSQL 16 and LangGraph. People sign in
through Keycloak; API clients use API keys that company admins create.

| Document | Contents |
| --- | --- |
| [`SPEC.md`](SPEC.md) | Behaviour: the single source of truth |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Environments, infrastructure, CI/CD, backups, operations |
| [`docs/architecture.md`](docs/architecture.md) | How the code is built: components, database roles, worker, conversation graph |
| [`docs/environment.md`](docs/environment.md) | Every environment variable (app, compose, scripts, tests) |
| [`AGENTS.md`](AGENTS.md) | Working rules for contributors: TDD, test rules, definition of done |

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Docker with Docker Compose (PostgreSQL, Keycloak, and the test suite's containers)

## Quick start

The fastest way to try it is the local scripts:

```bash
uv sync                    # install dependencies
scripts/local_up.sh        # start containers, migrate, create a test company and admin, run the API in the background
. .local/env.sh            # load TOKEN (valid 5 min; source again to refresh), API and COMPANY_ID
scripts/local_demo.sh      # create resources, a service and opening hours, then: availability → hold → book → cancel
scripts/local_chat.sh      # chat with the assistant as a client (type a number for a quick reply, /quit to leave)
scripts/local_up.sh stop   # stop the API (`down` also stops the containers)
```

The test admin is `admin@acme-clinic.test`. State lives in `.local/` (git-ignored). Use test
data only.

**Free-text chat needs a model.** Run `export ANTHROPIC_API_KEY=...` before `local_up.sh`, then
`local_demo.sh`. To use a local model instead:

```bash
CHAT_MODEL=ollama:llama3.1@http://localhost:11434 scripts/local_demo.sh
```

### Running the pieces by hand

```bash
uv sync
docker compose up -d postgres keycloak   # PostgreSQL on 127.0.0.1:5432, Keycloak on 127.0.0.1:8080 (admin/admin, local only)
docker compose --profile config run --rm keycloak-config   # (re)apply the realm files in deploy/keycloak/
export DATABASE_URL=postgresql+asyncpg://appointments:appointments@localhost:5432/appointments
uv run alembic upgrade head              # migrate (the app never migrates on startup)
uv run uvicorn appointments.main:app --reload
curl localhost:8000/health               # {"status":"ok"}
curl localhost:8000/ready                # 200 once the database is reachable and migrated
```

Optional local services:

```bash
uv run appointments worker               # background jobs: reminders, notifications, expiry, retention
docker compose --profile mail up -d mailpit   # mail catcher, UI on http://127.0.0.1:8025
docker compose --profile langfuse up -d  # Langfuse for conversation traces, http://127.0.0.1:3000
```

Without Twilio and Brevo settings, every message send fails (logged without details), so
one-time codes are not delivered outside tests.

## Using the API

Send `Authorization: Bearer <credential>` with every request:

- **People** (platform admins, company users) use a Keycloak access token.
- **API clients** use an API key starting with `apk_`.

`GET /v1/me` shows who you are signed in as. Errors are `application/problem+json`
(RFC 9457) with a `code` listed in SPEC.md 10.3. Every response carries an `X-Request-ID`.

The full API is described by the OpenAPI document:

```bash
uv run python scripts/export_openapi.py openapi.json
```

Main areas (details in SPEC.md 10 and [`docs/architecture.md`](docs/architecture.md)):

| Area | Examples |
| --- | --- |
| Booking | availability, holds, appointments, cancel, reschedule, waitlist |
| Conversation | `POST /v1/sessions`, `POST /v1/sessions/{id}/messages` |
| Admin | company settings, users, locations, services, resources, schedules, FAQ, API keys, webhooks, message templates, model registry |
| Staff | inbox, appointment handling, security events |
| GDPR | `GET /v1/clients/{id}/export`, `POST /v1/clients/{id}/erasure` |
| Platform | `/v1/platform/*`: onboarding companies (platform admins only) |
| Callbacks | `/v1/inbound/twilio/*`, `/v1/inbound/brevo/events` |

### Health and metrics

| Endpoint | Answer |
| --- | --- |
| `GET /health` | 200 `{"status":"ok"}` while the process is alive (no dependencies checked) |
| `GET /ready` | 200, or 503 with `reason`: `draining`, `database_unreachable` or `migrations_behind` |
| `GET /metrics` | Prometheus metrics; private, never routed by the edge |

The worker serves its own `/metrics` on `WORKER_METRICS_PORT`.

## Command-line tools

```bash
# First platform admin (does nothing if one exists); a second, break-glass admin with --additional
uv run appointments bootstrap-platform-admin --email ops@example.eu
uv run appointments bootstrap-platform-admin --email ops2@example.eu --additional

# Job worker: runs until SIGTERM; --once does one pass and exits (DATABASE_URL as app_jobs)
uv run appointments worker
uv run appointments worker --once
docker compose --profile worker up -d --build worker   # the worker as a local container

# After rotating the webhook encryption key (runbook R-07; DATABASE_URL as app_jobs)
uv run appointments reencrypt-webhook-secrets
```

`bootstrap-platform-admin` needs `KEYCLOAK_ADMIN_URL`, `KEYCLOAK_ADMIN_CLIENT_SECRET` and the
issuers, not the database. The new admin receives an email asking them to set a password and
configure a one-time-password app.

## Development

### Tests

```bash
uv run pytest                    # everything except model evaluations (testcontainers starts its own PostgreSQL)
uv run pytest -m "not slow"      # fast loop
uv run pytest --cov=src --cov-report=term-missing
```

Opt-in test groups:

| Command | What it runs |
| --- | --- |
| `uv run pytest -m slow` | Slow tests, e.g. against a real Keycloak container |
| `uv run pytest -m docker` | Tests that build or run Docker images |
| `uv run pytest -m staging` | Staging tests against the local stack, or real staging with `STAGING_API_URL` (`LOAD_COMPANIES`, `LOAD_DURATION` tune the load test) |
| `uv run pytest -m drill` | Backup restore drill (local stack) |
| `uv run pytest -m network` | Needs the internet: `pip-audit`, Trivy (nightly in CI) |
| `uv run pytest -m eval` | Real language models, test data only, never in CI (see below) |
| `uv run pytest tests/deploy/test_compose_up.py` | Local staging-like stack (`KEEP_STAGING_STACK=1` keeps it running) |
| `uv run pytest tests/deploy/test_langfuse_trace.py -m docker` | Checks that conversation traces reach Langfuse |

### Lint, types, security

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy src tests alembic scripts    # strict
uv run bandit -r src -c pyproject.toml   # source security scan
docker run --rm -v "$PWD/deploy/observability:/etc/prometheus:ro" --entrypoint promtool \
  prom/prometheus:v3.16.0 test rules /etc/prometheus/alerts_test.yml   # alert rule unit tests
```

### Model evaluations

Compare real models on the conversation tasks (costs money, test data only):

```bash
EVAL_MODELS="anthropic:claude-haiku-5-5,ollama:llama3.1@http://localhost:11434" uv run pytest -m eval -s
```

Reports go to `tests/eval/reports/`; prices per million tokens are in `tests/eval/prices.json`.

Only these tests read the provider credentials in your shell; every other test runs without them.
A model whose credentials are unset is skipped, naming them (`anthropic`: `ANTHROPIC_API_KEY`,
`openai_compatible`: `OPENAI_API_KEY`, `bedrock`: `AWS_REGION`, `vertex`: `GOOGLE_CLOUD_PROJECT`;
`ollama` needs none). Show the reasons with `-rs`: the message recommends Anthropic, OpenAI,
Google or a local Ollama model as `EVAL_MODELS` values and marks `[ready]` those whose credentials are set.
Without `EVAL_MODELS` the first ready one is used (Anthropic, OpenAI, Google, then a local Ollama,
which is skipped if it does not answer).

### Viewing conversation traces locally

```bash
docker compose --profile langfuse up -d --wait langfuse-web langfuse-worker
export LANGFUSE_HOST=http://localhost:3000 LANGFUSE_PUBLIC_KEY=pk-lf-local LANGFUSE_SECRET_KEY=sk-lf-local
uv run uvicorn appointments.main:app --reload   # with DATABASE_URL etc. as above
```

Start a session and send a message, then open http://localhost:3000 and sign in as
`dev@example.eu` / `langfuse-local` (local only). Under project *appointments* → *Traces*, each
turn is a `conversation_turn` trace with one span per graph node; model calls show model, tokens
and cost, never message text. Langfuse needs a few GB of free Docker disk space.

### Build

```bash
docker build -f deploy/docker/app.Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) -t appointments:dev .
uv run python scripts/render_config.py realms --env staging --domain staging.example.eu --out /tmp/realms
#   per-environment realm files; also: env, prometheus
```

## Configuration

All settings come from environment variables. The full reference, including compose, script
and test variables, is [`docs/environment.md`](docs/environment.md).

**Core**

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | — (required) | `postgresql+asyncpg://…` for the API, worker and Alembic; the role differs per process |
| `PLATFORM_DATABASE_URL` | `DATABASE_URL` | Connection as `app_platform` for `/v1/platform/*`; set it outside `local` |
| `APP_ENV` | `local` | `local`, `ci`, `staging` or `production` (see below) |
| `LOG_LEVEL` | `INFO` | JSON logs on stdout |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Public API URL, used in links sent to clients and for Twilio signatures |
| `SHUTDOWN_DRAIN_SECONDS` | `10` | After SIGTERM, `/ready` answers 503 this long before shutdown |
| `FORWARDED_ALLOW_IPS` | — | Read by uvicorn: proxies trusted to set the client address (`X-Forwarded-For`) |

With `APP_ENV=production` the app refuses to start unless `DATABASE_URL`,
`PLATFORM_DATABASE_URL`, both issuers, `KEYCLOAK_ADMIN_CLIENT_SECRET`,
`WEBHOOK_SECRET_ENCRYPTION_KEY` and an HTTPS `PUBLIC_BASE_URL` are set, and if
`ANTHROPIC_API_KEY` is set. It also blocks the model provider `anthropic`.

**Sign-in (Keycloak)**

| Variable | Default | Meaning |
| --- | --- | --- |
| `OIDC_PLATFORM_ISSUER` | `http://localhost:8080/realms/platform` | Exact issuer of platform admin tokens (HTTPS outside `local`) |
| `OIDC_CUSTOMERS_ISSUER` | `http://localhost:8080/realms/customers` | Exact issuer of company user tokens |
| `OIDC_AUDIENCE` | `appointments-api` | Required token audience |
| `OIDC_ALLOWED_ALGS` | `RS256,ES256` | Accepted signing algorithms; asymmetric only |
| `OIDC_PLATFORM_CLIENTS` | `platform-console,appointments-cli` | Accepted clients (`azp`) in the platform realm |
| `OIDC_CUSTOMERS_CLIENTS` | `admin-console,appointments-cli` | Accepted clients (`azp`) in the customers realm |
| `KEYCLOAK_ADMIN_URL` | `http://localhost:8080` | Keycloak base URL for its admin API |
| `KEYCLOAK_ADMIN_CLIENT_ID` | `appointments-admin` | Service-account client in both realms |
| `KEYCLOAK_ADMIN_CLIENT_SECRET` | — | Its secret |

**API limits and webhooks**

| Variable | Default | Meaning |
| --- | --- | --- |
| `API_KEY_RATE_LIMIT_PER_MINUTE` | `600` | Requests per minute per secret API key, per API process |
| `PUBLISHABLE_KEY_RATE_LIMIT_PER_MINUTE` | `60` | The same for publishable keys |
| `WEBHOOK_SECRET_ENCRYPTION_KEY` | — | Base64 of 32 random bytes (`openssl rand -base64 32`); without it no webhook can be created |
| `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` | — | Only during a key rotation (runbook R-07): the old key |

**Worker**

| Variable | Default | Meaning |
| --- | --- | --- |
| `WORKER_POLL_SECONDS` | `5` | Sleep between passes when no job has work |
| `WORKER_METRICS_PORT` | `9100` | Port of the worker's `/metrics`; `0` turns it off |

**Messaging** (each provider is off until all its variables are set)

| Variable | Meaning |
| --- | --- |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `TWILIO_SMS_FROM` | WhatsApp and SMS through Twilio; the token also verifies Twilio callbacks |
| `BREVO_API_KEY`, `EMAIL_FROM` | Email through Brevo |
| `BREVO_WEBHOOK_TOKEN` | Token Brevo sends to `/v1/inbound/brevo/events` |

**Language models.** Which model each conversation step uses is configured at run time in the
model registry (`/v1/model-registry`). The providers read their usual credentials:

| Variable | Provider |
| --- | --- |
| `ANTHROPIC_API_KEY` | `anthropic`: development and test data only, refused in production |
| `OPENAI_API_KEY` | `openai_compatible` (Mistral, vLLM, …; the URL is the registry's `base_url`) |
| `AWS_REGION` + AWS default credentials | `bedrock` (an EU region) |
| `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` + Google default credentials | `vertex` (an EU location) |

**Tracing and tests**

| Variable | Default | Meaning |
| --- | --- | --- |
| `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | — | Send conversation traces to Langfuse; if any is empty, no traces |
| `LANGFUSE_PORT` | `3000` | Compose only: host port of the local Langfuse |
| `T_D_18_LANGFUSE_URL` | — | Tests only: reuse a running local Langfuse |
| `EVAL_MODELS` | first ready provider | `-m eval` only: `provider:model[@base_url]`, comma separated; unset → the first of `anthropic:claude-haiku-5-5` (`ANTHROPIC_API_KEY`), OpenAI (`OPENAI_API_KEY` + `EVAL_OPENAI_MODEL`), Google (`GOOGLE_CLOUD_PROJECT` + `EVAL_VERTEX_MODEL`), else `ollama:llama3.1@http://localhost:11434` |
| `EVAL_OPENAI_MODEL` | | `-m eval` only: OpenAI model id when it is picked without `EVAL_MODELS` |
| `EVAL_VERTEX_MODEL` | | `-m eval` only: Vertex (Google) model id when it is picked without `EVAL_MODELS` |

## Deployment

- [`docs/deployment-guide.md`](docs/deployment-guide.md): EU hosting, topology, releases, operations.
- [`docs/runbooks/`](docs/runbooks/README.md): step-by-step procedures R-01 … R-10, linked from the alerts.
- [`docs/environment.md`](docs/environment.md): every environment variable.
- Deploy a release: `scripts/deploy.sh release <env> <sha>`. Smoke tests: `scripts/smoke_test.py`.
  Restore drill: `scripts/restore_drill.sh`. Load test: `deploy/load/baseline.js` (k6).
  Prepare a VM: `deploy/vm/bootstrap.sh`.
- Images are in `deploy/docker/`, compose files in `deploy/compose/`, per-environment settings in
  `deploy/env/`.

**Secrets** live only in SOPS-encrypted files, `deploy/secrets/<env>.sops.yaml`. CI scans the
full git history with gitleaks.
