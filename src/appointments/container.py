"""Process-wide services built at startup; tests replace ports through `AppOverrides`."""

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.adapters.http_jwks import HttpJwksSource
from appointments.adapters.system_clock import SystemClock
from appointments.adapters.system_random import SystemRandomSource
from appointments.auth.resolver import CredentialResolver
from appointments.auth.tokens import AccessTokenValidator, RealmConfig
from appointments.config import Settings
from appointments.db.database import Database, EngineDatabase
from appointments.ports.clock import Clock
from appointments.ports.random import RandomSource


@dataclass(frozen=True)
class AppOverrides:
    clock: Clock | None = None
    random: RandomSource | None = None
    database: Database | None = None


@dataclass(frozen=True)
class Services:
    clock: Clock
    random: RandomSource
    database: Database
    resolver: CredentialResolver


def jwks_url(issuer: str) -> str:
    """Keycloak publishes each realm's signing keys here."""
    return f"{issuer.rstrip('/')}/protocol/openid-connect/certs"


def build_services(
    settings: Settings, engine: AsyncEngine, http: httpx.AsyncClient, overrides: AppOverrides
) -> Services:
    clock = overrides.clock or SystemClock()
    database = overrides.database or EngineDatabase(engine)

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
        resolver=CredentialResolver(validator, database, clock),
    )
