"""Process-wide services built at startup; tests replace ports through `AppOverrides`."""

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.adapters.http_jwks import HttpJwksSource
from appointments.adapters.keycloak_admin import KeycloakAdmin
from appointments.adapters.system_clock import SystemClock
from appointments.adapters.system_random import SystemRandomSource
from appointments.auth.resolver import CredentialResolver, KeyRateLimits
from appointments.auth.tokens import AccessTokenValidator, RealmConfig
from appointments.config import Settings, realm_of
from appointments.crypto import SecretBox
from appointments.db.database import Database, EngineDatabase
from appointments.ports.clock import Clock
from appointments.ports.identity_provider import IdentityProviderPort
from appointments.ports.random import RandomSource


@dataclass(frozen=True)
class AppOverrides:
    clock: Clock | None = None
    random: RandomSource | None = None
    database: Database | None = None
    identity_provider: IdentityProviderPort | None = None


@dataclass(frozen=True)
class Services:
    clock: Clock
    random: RandomSource
    database: Database
    resolver: CredentialResolver
    identity_provider: IdentityProviderPort
    secret_box: SecretBox | None = None  # None: webhook endpoints cannot be created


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
    return Services(
        clock=clock,
        random=overrides.random or SystemRandomSource(),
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
        secret_box=(
            SecretBox.from_base64(settings.webhook_secret_encryption_key)
            if settings.webhook_secret_encryption_key
            else None
        ),
    )
