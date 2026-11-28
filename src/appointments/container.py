"""Process-wide services built at startup; tests replace ports through `AppOverrides`."""

from dataclasses import dataclass
from typing import Any

import httpx
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.adapters.chat_models import RegistryChatModelFactory
from appointments.adapters.http_jwks import HttpJwksSource
from appointments.adapters.keycloak_admin import KeycloakAdmin
from appointments.adapters.lingua_detector import LinguaLanguageDetector
from appointments.adapters.providers import build_email, build_messaging
from appointments.adapters.system_clock import SystemClock
from appointments.adapters.system_random import SystemRandomSource
from appointments.auth.resolver import CredentialResolver, KeyRateLimits
from appointments.auth.throttle import FixedWindowRateLimiter
from appointments.auth.tokens import AccessTokenValidator, RealmConfig
from appointments.config import Settings, realm_of
from appointments.conversation.deps import Deps
from appointments.conversation.graph import build_graph
from appointments.conversation.registry import ModelRegistry
from appointments.crypto import SecretBox
from appointments.db.database import Database, EngineDatabase
from appointments.observability.model_metrics import MeteredModels
from appointments.observability.tracing import NO_OP_TRACER, TRACER_NAME
from appointments.ports.chat_model import ChatModelFactory
from appointments.ports.clock import Clock
from appointments.ports.email import EmailPort
from appointments.ports.identity_provider import IdentityProviderPort
from appointments.ports.language import LanguageDetector
from appointments.ports.messaging import MessagingPort
from appointments.ports.random import RandomSource
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services.client_verification import CODE_REQUEST_WINDOW
from appointments.services.notices import Notices
from appointments.services.sessions import Conversations
from appointments.services.waitlist import Waitlist


@dataclass(frozen=True)
class AppOverrides:
    clock: Clock | None = None
    random: RandomSource | None = None
    database: Database | None = None
    identity_provider: IdentityProviderPort | None = None
    messaging: MessagingPort | None = None
    email: EmailPort | None = None
    waitlist: CapacityFreedHook | None = None
    chat_models: ChatModelFactory | None = None
    checkpointer: BaseCheckpointSaver[Any] | None = None
    language_detector: LanguageDetector | None = None
    tracer_provider: TracerProvider | None = None  # None: no traces exported


@dataclass(frozen=True)
class Services:
    clock: Clock
    random: RandomSource
    database: Database
    resolver: CredentialResolver
    identity_provider: IdentityProviderPort
    messaging: MessagingPort
    email: EmailPort
    waitlist: CapacityFreedHook
    notices: Notices
    chat_models: ChatModelFactory
    conversations: Conversations
    otp_limiter: FixedWindowRateLimiter
    secret_box: SecretBox | None = None  # None: webhook endpoints cannot be created
    # Registry providers refused in this environment (production: `anthropic`, T-D-19).
    blocked_model_providers: frozenset[str] = frozenset()


def jwks_url(issuer: str) -> str:
    """Keycloak publishes each realm's signing keys here."""
    return f"{issuer.rstrip('/')}/protocol/openid-connect/certs"


def build_services(
    settings: Settings,
    engine: AsyncEngine,
    http: httpx.AsyncClient,
    overrides: AppOverrides,
    platform_engine: AsyncEngine | None = None,
) -> Services:
    clock = overrides.clock or SystemClock()
    random = overrides.random or SystemRandomSource()
    notices = Notices(settings.public_base_url)
    database = overrides.database or EngineDatabase(engine, platform_engine)

    def realm(name: str, issuer: str, clients: frozenset[str]) -> RealmConfig:
        jwks = HttpJwksSource(http, jwks_url(issuer), clock)
        return RealmConfig(name, issuer, clients, jwks)  # type: ignore[arg-type]

    validator = AccessTokenValidator(
        realms=[
            realm("platform", settings.oidc_platform_issuer, settings.platform_clients),
            realm("customers", settings.oidc_customers_issuer, settings.customers_clients),
        ],
        audience=settings.oidc_audience,
        allowed_algs=settings.allowed_algs,
        clock=clock,
    )
    messaging = overrides.messaging or build_messaging(settings, http, clock)
    waitlist = overrides.waitlist or Waitlist(clock, random, notices)
    chat_models = MeteredModels(
        overrides.chat_models
        or RegistryChatModelFactory(
            ModelRegistry(database, clock), settings.blocked_model_providers
        )
    )
    detector = overrides.language_detector or LinguaLanguageDetector()
    provider = overrides.tracer_provider
    tracer = provider.get_tracer(TRACER_NAME) if provider is not None else NO_OP_TRACER
    deps = Deps(database, clock, random, notices, waitlist, chat_models, detector, tracer)
    # The app passes the Postgres checkpointer (`main.create_app`); in memory otherwise.
    graph = build_graph(overrides.checkpointer or InMemorySaver())
    return Services(
        clock=clock,
        random=random,
        database=database,
        resolver=CredentialResolver(
            validator,
            database,
            clock,
            KeyRateLimits(
                settings.api_key_rate_limit_per_minute,
                settings.publishable_key_rate_limit_per_minute,
            ),
        ),
        identity_provider=overrides.identity_provider
        or KeycloakAdmin(
            http,
            base_url=settings.keycloak_admin_url,
            client_id=settings.keycloak_admin_client_id,
            client_secret=settings.keycloak_admin_client_secret,
            platform_realm=realm_of(settings.oidc_platform_issuer),
            customers_realm=realm_of(settings.oidc_customers_issuer),
            clock=clock,
        ),
        messaging=messaging,
        email=overrides.email or build_email(settings, http),
        waitlist=waitlist,
        notices=notices,
        chat_models=chat_models,
        conversations=Conversations(graph, deps),
        otp_limiter=FixedWindowRateLimiter(clock, CODE_REQUEST_WINDOW),
        secret_box=(
            SecretBox.from_base64(
                settings.webhook_secret_encryption_key,
                previous=settings.webhook_secret_encryption_key_previous,
            )
            if settings.webhook_secret_encryption_key
            else None
        ),
        blocked_model_providers=settings.blocked_model_providers,
    )
