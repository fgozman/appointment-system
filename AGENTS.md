# AGENTS.md — Appointment System

Multi-tenant appointment platform, delivered as a Web API only in v1 (FastAPI + PostgreSQL 16 + LangGraph).
People sign in through Keycloak (OAuth 2.0 / OIDC, JWT access tokens); API clients use API keys that company admins create.
**`SPEC.md` is the single source of truth** for behaviour; **`DEPLOYMENT.md`** for environments, infrastructure,
CI/CD, backups and operations. Read the sections relevant to your task before writing code.
If the spec is ambiguous or contradicts itself, stop and ask. Do not guess. If you change behaviour,
update `SPEC.md` in the same commit.

## How work is organised

- Work happens in phases (SPEC.md section 15). Work on one phase at a time, in order.
- Do not start a phase until every test of all earlier phases passes.
- Each phase lists its tests by id (`T-Pn-xx`), plus deployment tests (`T-D-xx`) per DEPLOYMENT.md 19.2. Those tests are the acceptance criteria: write them first.
- At the start of a session, run the full test suite and report what passes before changing anything.

## TDD loop (every behaviour)

1. **Red:** write one failing test. Its name contains the test id or rule id, e.g.
   `test_T_P4_02_hold_on_taken_slot_returns_409` or `test_BR04_overlapping_hold_rejected`.
   Run it and confirm it fails for the expected reason.
2. **Green:** write the minimum code that makes it pass.
3. **Refactor:** clean up while every test stays green. No behaviour change.
4. Run tests, lint and type checks before every commit.
5. Commit with the id in the message: `P4 T-P4-07: reject booking past cutoff`.

Never write production code without a failing test that needs it.

## Commands

```bash
uv sync                              # install
docker compose up -d postgres keycloak   # local database and identity provider (realms from deploy/keycloak/)
docker compose --profile config run --rm keycloak-config   # re-apply realm files (keycloak-config-cli, reverts drift)
uv run alembic upgrade head          # migrate
uv run appointments bootstrap-platform-admin --email ops@example.eu   # first platform super admin (once)
uv run appointments worker           # job worker (DATABASE_URL as app_jobs); --once for a single pass
docker compose --profile worker up -d --build worker   # the worker as a local container
uv run pytest                        # all tests (testcontainers starts its own Postgres)
uv run pytest -m "not slow"          # fast loop
uv run pytest -m eval                # opt-in: real model evaluations (EVAL_MODELS), never in CI
uv run pytest --cov=src --cov-report=term-missing
uv run ruff check . && uv run ruff format --check .
uv run mypy src                      # strict (CI: uv run mypy src tests alembic scripts)
uv run uvicorn appointments.main:app --reload
scripts/local_up.sh                  # manual testing: stack + test company + API in background (stop|down); writes .local/env.sh
scripts/local_demo.sh                # manual testing: catalogue + booking walk-through (CHAT_MODEL=provider:model[@base_url] registers chat models)
scripts/local_chat.sh                # manual testing: chat with the assistant as a client
uv run pytest -m docker              # deployment tests that build/run images (T-D-01, T-D-13 gitleaks)
uv run pytest -m slow                # slow tests, e.g. T-P2-43 against a real Keycloak container (needs Docker)
uv run appointments reencrypt-webhook-secrets   # webhook key rotation (R-07), as app_jobs
uv run pytest tests/deploy/test_compose_up.py   # T-P10-04: local staging-like stack (KEEP_STAGING_STACK=1 keeps it)
uv run pytest -m staging                  # staging tests (local stack, or real staging with STAGING_API_URL); LOAD_COMPANIES/LOAD_DURATION for T-P10-02
uv run pytest -m drill                    # restore drill T-D-10 (local stack)
uv run pytest -m network             # needs the internet: pip-audit (T-P10-03), Trivy (T-D-02); nightly
uv run bandit -r src -c pyproject.toml   # source security scan (T-P10-03)
uv run python scripts/export_openapi.py openapi.json   # generate + validate the OpenAPI document
uv run python scripts/render_config.py realms --env staging --domain staging.example.eu --out /tmp/realms   # per-environment realm files (also: env, prometheus)
docker build -f deploy/docker/app.Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) -t appointments:dev .
docker compose --profile langfuse up -d   # local Langfuse (traces), 127.0.0.1:3000; mailpit: --profile mail
docker run --rm -v "$PWD/deploy/observability:/etc/prometheus:ro" --entrypoint promtool prom/prometheus:v3.16.0 test rules /etc/prometheus/alerts_test.yml   # T-D-15
```

Key environment variables: `DATABASE_URL`, `OIDC_PLATFORM_ISSUER`, `OIDC_CUSTOMERS_ISSUER`, `OIDC_AUDIENCE` (`appointments-api`),
`OIDC_ALLOWED_ALGS` (`RS256,ES256`), `OIDC_PLATFORM_CLIENTS` (`platform-console,appointments-cli`), `OIDC_CUSTOMERS_CLIENTS` (`admin-console,appointments-cli`), `KEYCLOAK_ADMIN_URL`, `KEYCLOAK_ADMIN_CLIENT_ID`, `KEYCLOAK_ADMIN_CLIENT_SECRET`,
`PLATFORM_DATABASE_URL` (`app_platform` connection; unset → `DATABASE_URL`, local only), `API_KEY_RATE_LIMIT_PER_MINUTE` (`600`), `PUBLISHABLE_KEY_RATE_LIMIT_PER_MINUTE` (`60`), `WEBHOOK_SECRET_ENCRYPTION_KEY` (base64 of 32 bytes, from SOPS), `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` (only during a key rotation, R-07), `APP_ENV` (`local`), `LOG_LEVEL` (`INFO`), `SHUTDOWN_DRAIN_SECONDS` (`10`, `/ready` answers 503 this long after SIGTERM), `PUBLIC_BASE_URL` (`http://localhost:8000`, links in messages and the URL Twilio signs), `WORKER_POLL_SECONDS` (`5`), `WORKER_METRICS_PORT` (`9100`, `0` = off), `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `TWILIO_SMS_FROM`, `BREVO_API_KEY`, `EMAIL_FROM`, `BREVO_WEBHOOK_TOKEN` (all empty = provider not configured), `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` (all empty = no traces), `LANGFUSE_PORT` (compose, `3000`), `T_D_18_LANGFUSE_URL` (test only: reuse a running local Langfuse), model provider credentials read by LangChain: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` (`openai_compatible`), `AWS_REGION` (`bedrock`), `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` (`vertex`), `EVAL_MODELS` (`-m eval` only: `provider:model[@base_url]`, comma separated; unset → the first ready of Anthropic, OpenAI, Google, local Ollama), `EVAL_OPENAI_MODEL`, `EVAL_VERTEX_MODEL` (`-m eval` only: the model id used when OpenAI or Google is picked without `EVAL_MODELS`).

When you add a command or an environment variable, add it here and to `README.md`.

## Test rules

- **Layers:**
  - unit tests for pure logic: slots, policies, the state machine
  - integration tests against real PostgreSQL via testcontainers
  - API tests through the FastAPI test client
  - a few end-to-end conversation tests
- **No wall clock:** inject `Clock`; tests use `FakeClock`. Use `time-machine` only where a library reads the clock itself.
- **No randomness:** inject `RandomSource` (seeded in tests) for reference codes and one-time codes.
- **No network:** every external service sits behind a port in `src/appointments/ports/`, with a fake in `tests/fakes/`.
  - Messaging, email and the chat model each have a fake.
  - HTTP adapters are tested with `respx`.
- **No real language models** except in `-m eval`. Use `FakeChatModel` with scripted structured outputs.
- **No ambient provider credentials:** an autouse fixture (`tests/conftest.py`) removes `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, AWS and Google credentials from every test except `-m eval`; a test that needs one sets it with `monkeypatch`.
- **Database tests:**
  - Each test runs in a transaction that is rolled back.
  - The schema comes from Alembic migrations, never `create_all`.
  - Row-level security tests connect as the `app_api` role.
- **Concurrency tests** (double booking, waitlist accepts) use real parallel connections, never mocks.
- **Time zones:** company zone defaults to `Europe/Bucharest`. Cover daylight-saving dates with `hypothesis` property tests.
- **Contract:** API responses in tests are validated against the generated OpenAPI document.
- **Auth in tests:**
  - Sign access tokens with a locally generated RSA key pair; serve its JWKS with `respx`.
  - Build tokens with a helper (`make_token(realm, roles, organization, exp, ...)`) so negative cases are one line each.
  - Fake Keycloak's admin API through `IdentityProviderPort`.
  - Only T-P2-43 starts a real Keycloak container (marked `slow`). Never call a shared or production IdP.

## Definition of done (per phase)

- `uv run pytest` is green for this phase and all earlier ones.
- ruff (lint and format) and `mypy --strict` pass.
- Coverage of the phase's modules is at least 90%.
- Migrations upgrade from empty and downgrade one step.
- The OpenAPI document regenerates and validates.
- `README.md` is updated for new commands or variables.

## Architecture rules

- **Route handlers stay thin:** parse, check scope, call a service, serialise. Business logic lives in `domain/` (pure) and `services/` (use cases).
- **The database enforces booking integrity:**
  - exclusion constraint for capacity-1 resources
  - locking trigger for capacity-N resources
  - check constraints
  - row-level security
  - Never weaken or remove a constraint to make a test pass. Map `exclusion_violation` to HTTP 409 `slot_taken`.
- **Authentication:** the API is an OAuth 2.0 resource server only. Never build login, password handling or token issuing; Keycloak does that.
  - A credential starting with `apk_` is an API key; anything else must be a valid JWT (SPEC.md 10.4, all nine checks).
  - Both resolve to one `Principal` (type, subject, company, scopes), created in a FastAPI dependency.
- **Authorization:** every route declares its scopes, and `user_token_required` where BR-23 says so. Never check roles inside handlers.
- **Tenancy:** the company comes only from the principal (token organization claim or API key record), never from the request.
  - Every request runs `SET LOCAL app.company_id` from it. Never query across tenants in API code.
  - Platform routes use the `app_platform` database role, which cannot read tenant business tables.
- **Appointment state changes** go through the state machine in `domain/` (SPEC.md 5.2). Any other transition raises `invalid_transition`.
- **Language models never write to the database.** They return validated structured output; code calls the same services the API uses.
- **Models come from the model registry** through `ChatModelFactory`. Never hard-code a provider or model name in a node.
- **Errors** are RFC 9457 problem+json with a `code` from SPEC.md 10.3.

## Safety rules

- Never log message content, phone numbers, emails, one-time codes, access or refresh tokens, API keys or secrets at INFO level or above.
- Never accept `alg: none` or `HS*` tokens, skip `aud`/`iss` checks, or widen the 60 s clock leeway.
- Never enable the password or implicit grant in a production realm export. Only `test-realm.json` may have a direct-grant test client.
- Never store an API key or webhook secret in clear; return it once, at creation.
- Never send one-time codes or fields marked `sensitive` to a language model.
- Never call real Twilio, Brevo or model APIs from tests (except `-m eval`).
- Never commit secrets. Configuration comes from environment variables via `config.py`; deployed secrets live only in SOPS-encrypted files (`deploy/secrets/*.sops.yaml`).
- Never pin an image to `latest`, publish a port not listed in DEPLOYMENT.md section 4, or make the app migrate the database on startup.
- Development uses the Anthropic API with test data only. Do not load real client data.

## Code style

- Python 3.12, type hints everywhere, `mypy --strict` clean.
- Use Pydantic v2 for API and structured-output models, and SQLAlchemy 2 async for persistence.
- Name things with the spec's glossary terms: company, service, resource, slot, hold, appointment, client, session.
- Keep functions small. Write docstrings only where intent is not obvious from names and tests.
- Add no dependency outside SPEC.md 4.1 without updating the spec.
