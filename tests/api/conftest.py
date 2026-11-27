import base64
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.adapters.http_webhooks import HttpWebhookSender
from appointments.config import Settings
from appointments.container import AppOverrides
from appointments.crypto import SecretBox
from appointments.domain.api_keys import ApiKeyKind, generate_api_key
from appointments.main import create_app
from appointments.services.notices import Notices
from appointments.worker.jobs import WorkerDeps
from appointments.worker.runner import Worker
from tests.api.asgi import running
from tests.api.contract import OpenApiContract
from tests.api.database import SharedConnectionDatabase
from tests.auth.tokens import (
    CUSTOMERS_ISSUER,
    PLATFORM_ISSUER,
    JwksServer,
    SigningKey,
    TokenFactory,
    organization,
)
from tests.fakes.chat_model import FakeChatModelFactory
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail
from tests.fakes.identity_provider import FakeIdentityProvider
from tests.fakes.language import FakeLanguageDetector
from tests.fakes.messaging import FakeMessaging
from tests.fakes.random import FakeRandomSource
from tests.fakes.waitlist import RecordingWaitlist
from tests.integration import factories

# Nothing listens on port 1: any database access fails fast.
UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="local", database_url=UNREACHABLE_DB)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), raise_server_exceptions=False) as test_client:
        yield test_client


# --- Authenticated API tests against the rolled-back test database ------------------------


NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
WEBHOOK_KEY = base64.b64encode(bytes(range(32))).decode()  # test-only, deterministic
TWILIO_TOKEN = "test-twilio-auth-token"
BREVO_TOKEN = "test-brevo-webhook-token"
PUBLIC_BASE_URL = "https://api.example.eu"


def bearer(credential: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential}"}


async def security_events(conn: AsyncConnection, event_type: str | None = None) -> list[Any]:
    """Security events in creation order, read as the test superuser (no RLS)."""
    from sqlalchemy import text

    query = "SELECT * FROM security_events"
    if event_type:
        query += " WHERE event_type = :t"
    rows = await conn.execute(text(query + " ORDER BY created_at, id"), {"t": event_type})
    return list(rows)


@pytest.fixture
def platform_headers(tokens: TokenFactory) -> dict[str, str]:
    return bearer(tokens.make_token("platform", ("platform_admin",), sub="ops-admin-1"))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def tokens(clock: FakeClock) -> TokenFactory:
    return TokenFactory(clock, SigningKey.rsa("test-key"))


@pytest.fixture
def http_mock() -> Iterator[respx.MockRouter]:
    """Every outgoing httpx request of the test goes here (JWKS, webhooks, providers)."""
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
def jwks(tokens: TokenFactory, http_mock: respx.MockRouter) -> JwksServer:
    return JwksServer(http_mock, [tokens.key])


@pytest.fixture
def database(db_connection: AsyncConnection) -> SharedConnectionDatabase:
    return SharedConnectionDatabase(db_connection)


@pytest.fixture
def auth_settings() -> Settings:
    return Settings(
        app_env="local",
        database_url=UNREACHABLE_DB,
        oidc_platform_issuer=PLATFORM_ISSUER,
        oidc_customers_issuer=CUSTOMERS_ISSUER,
        webhook_secret_encryption_key=WEBHOOK_KEY,
        public_base_url=PUBLIC_BASE_URL,
        twilio_auth_token=TWILIO_TOKEN,
        brevo_webhook_token=BREVO_TOKEN,
    )


@pytest.fixture
def idp() -> FakeIdentityProvider:
    return FakeIdentityProvider()


@pytest.fixture
def messaging() -> FakeMessaging:
    return FakeMessaging()


@pytest.fixture
def email() -> FakeEmail:
    return FakeEmail()


@pytest.fixture
def waitlist() -> RecordingWaitlist:
    return RecordingWaitlist()


@pytest.fixture
def chat_models() -> FakeChatModelFactory:
    return FakeChatModelFactory()


@pytest.fixture
def app_overrides(
    clock: FakeClock,
    database: SharedConnectionDatabase,
    idp: FakeIdentityProvider,
    messaging: FakeMessaging,
    email: FakeEmail,
    waitlist: RecordingWaitlist,
    chat_models: FakeChatModelFactory,
) -> AppOverrides:
    return AppOverrides(
        clock=clock,
        random=FakeRandomSource(seed=11),
        database=database,
        identity_provider=idp,
        messaging=messaging,
        email=email,
        waitlist=waitlist,
        chat_models=chat_models,
        language_detector=FakeLanguageDetector(),
        checkpointer=InMemorySaver(),  # T-P8-16 covers the Postgres checkpointer
    )


@asynccontextmanager
async def _api(settings: Settings, overrides: AppOverrides) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, overrides=overrides)
    contract = OpenApiContract(app.openapi())
    async with running(app) as client:
        client.event_hooks["response"].append(contract.hook())  # every response, T-P2-17
        client.contract = contract  # type: ignore[attr-defined]
        yield client


@pytest.fixture
async def api(
    auth_settings: Settings, app_overrides: AppOverrides, jwks: JwksServer
) -> AsyncIterator[httpx.AsyncClient]:
    async with _api(auth_settings, app_overrides) as client:
        yield client


@pytest.fixture
async def api_without_provider_secrets(
    auth_settings: Settings, app_overrides: AppOverrides, jwks: JwksServer
) -> AsyncIterator[httpx.AsyncClient]:
    """No Twilio auth token or Brevo webhook token configured."""
    settings = auth_settings.model_copy(update={"twilio_auth_token": "", "brevo_webhook_token": ""})
    async with _api(settings, app_overrides) as client:
        yield client


@pytest.fixture
async def worker(
    database: SharedConnectionDatabase,
    clock: FakeClock,
    messaging: FakeMessaging,
    email: FakeEmail,
    waitlist: RecordingWaitlist,
    http_mock: respx.MockRouter,
) -> AsyncIterator[Worker]:
    """The worker on the test's connection, as `app_jobs`, with the API's fakes; its
    webhook calls go to `http_mock`."""
    async with httpx.AsyncClient() as http:
        deps = WorkerDeps(
            clock,
            messaging,
            email,
            Notices(PUBLIC_BASE_URL),
            waitlist,
            HttpWebhookSender(http),
            SecretBox.from_base64(WEBHOOK_KEY),
        )
        yield Worker(database, deps)


@dataclass
class ApiTenant:
    """A company with an IdP organization and an active company admin."""

    company_id: uuid.UUID
    org_id: str
    admin_id: uuid.UUID
    admin_subject: str
    conn: AsyncConnection
    tokens: TokenFactory

    def token(
        self, roles: tuple[str, ...] = ("company_admin",), sub: str | None = None, **claims: object
    ) -> str:
        return self.tokens.make_token(
            "customers",
            roles,
            organization(self.org_id),
            sub=sub or self.admin_subject,
            **claims,  # type: ignore[arg-type]
        )

    def headers(
        self, roles: tuple[str, ...] = ("company_admin",), sub: str | None = None
    ) -> dict[str, str]:
        return bearer(self.token(roles, sub))

    async def add_user(self, roles: tuple[str, ...] = ("staff",), **values: Any) -> str:
        subject = str(uuid.uuid4())
        await factories.create_company_user(
            self.conn, self.company_id, roles, idp_subject=subject, **values
        )
        return subject

    async def api_key(
        self, scopes: tuple[str, ...] = ("admin",), kind: ApiKeyKind = "secret", **values: Any
    ) -> str:
        generated = generate_api_key(FakeRandomSource(seed=uuid.uuid4().int), kind)
        await factories.create_api_key(
            self.conn,
            self.company_id,
            self.admin_id,
            generated.key_id,
            generated.key_hash,
            scopes,
            kind=kind,
            **values,
        )
        return generated.key


async def _api_tenant(conn: AsyncConnection, tokens: TokenFactory) -> ApiTenant:
    org_id = str(uuid.uuid4())
    company_id = await factories.create_company(conn, idp_organization_id=org_id)
    subject = str(uuid.uuid4())
    admin_id = await factories.create_company_user(conn, company_id, idp_subject=subject)
    return ApiTenant(company_id, org_id, admin_id, subject, conn, tokens)


@pytest.fixture
async def tenant_a(db_connection: AsyncConnection, tokens: TokenFactory) -> ApiTenant:
    return await _api_tenant(db_connection, tokens)


@pytest.fixture
async def tenant_b(db_connection: AsyncConnection, tokens: TokenFactory) -> ApiTenant:
    return await _api_tenant(db_connection, tokens)
