# Appointment System

Multi-tenant appointment platform: a Web API (FastAPI + PostgreSQL 16 + LangGraph).
Behaviour is specified in [`SPEC.md`](SPEC.md), operations in [`DEPLOYMENT.md`](DEPLOYMENT.md),
working rules in [`AGENTS.md`](AGENTS.md).

## Quick start (local)

```bash
uv sync                                   # install (Python 3.12)
docker compose up -d postgres             # PostgreSQL 16 on 127.0.0.1:5432 (deploy/compose/compose.dev.yml)
export DATABASE_URL=postgresql+asyncpg://appointments:appointments@localhost:5432/appointments
uv run alembic upgrade head               # migrate (the app never migrates on startup)
uv run uvicorn appointments.main:app --reload
curl localhost:8000/health                # {"status":"ok"}
curl localhost:8000/ready                 # 200 when the database is reachable and at head
```

## Commands

```bash
uv run pytest                             # all tests except eval (testcontainers starts its own Postgres)
uv run pytest -m "not slow"               # fast loop
uv run pytest -m docker                   # deployment tests that build or run images
uv run pytest -m eval                     # opt-in real model evaluations, never in CI
uv run pytest --cov=src --cov-report=term-missing
uv run ruff check . && uv run ruff format --check .
uv run mypy src tests alembic scripts     # strict
uv run python scripts/export_openapi.py openapi.json   # generate + validate OpenAPI 3.1
docker build -f deploy/docker/app.Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) -t appointments:dev .
```

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | — (required) | `postgresql+asyncpg://…` connection for the API and Alembic |
| `APP_ENV` | `local` | `local`, `ci`, `staging`, `production` |
| `LOG_LEVEL` | `INFO` | Root log level; logs are JSON on stdout |
| `SHUTDOWN_DRAIN_SECONDS` | `10` | After SIGTERM, `/ready` answers 503 this long before shutdown starts |

Further variables (OIDC, Keycloak, Twilio, Brevo, models, Langfuse) arrive with later phases; see DEPLOYMENT.md 6.1.

## Operations endpoints

- `GET /health` → 200 `{"status":"ok"}`; process alive, no dependencies.
- `GET /ready` → 200 `{"status":"ok"}`, or 503 `{"status":"not_ready","reason":…}` with reason
  `draining`, `database_unreachable` or `migrations_behind`.
- Every response carries `X-Request-ID` (a valid incoming value is reused); errors are
  `application/problem+json` (RFC 9457) with a `code` from SPEC.md 10.3.

## Database

Migrations create the full schema (SPEC 11), row-level security and the roles `app_api`,
`app_jobs` (BYPASSRLS), `app_platform` and `app_readonly` as `NOLOGIN` (DEPLOYMENT.md 7.2).
Provisioning grants `LOGIN` and passwords outside git, e.g. `ALTER ROLE app_api LOGIN PASSWORD '…'`.
The API must connect as `app_api` (not the owner) for row-level security to apply.

## Container image

`deploy/docker/app.Dockerfile` builds one image for api, worker, migrate and CLI: non-root (uid 10001),
runs with a read-only root filesystem (`--read-only --tmpfs /tmp`), pinned base images, OCI labels.
Default command: `uvicorn` with 2 workers and a 30 s graceful shutdown.

## Secrets

Only SOPS-encrypted `deploy/secrets/<env>.sops.yaml` files; CI runs gitleaks on the full history.
