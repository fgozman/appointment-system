"""Credential → Principal (SPEC 10.4): API keys (`apk_`) and JWT access tokens."""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from appointments.auth.cache import TtlCache
from appointments.auth.errors import AccessDenied, AuthenticationFailed
from appointments.auth.principal import Principal, known_roles, scopes_for_roles
from appointments.auth.throttle import FailureTracker, FixedWindowRateLimiter
from appointments.auth.tokens import AccessTokenValidator, VerifiedToken
from appointments.db import auth_lookups
from appointments.db.auth_lookups import CompanyStatus, CompanyUserStatus
from appointments.db.database import Database
from appointments.domain.api_keys import API_KEY_PREFIX, hash_api_key, hashes_match, parse_api_key
from appointments.errors import AppError
from appointments.ports.clock import Clock
from appointments.services import security_events
from appointments.services.security_events import SecurityEvent

logger = logging.getLogger(__name__)

STATUS_CACHE_TTL = timedelta(seconds=60)
LAST_USED_RESOLUTION = timedelta(minutes=1)
FAILURE_THRESHOLD = 10
FAILURE_WINDOW = timedelta(minutes=5)


@dataclass(frozen=True)
class Caller:
    """Where the request comes from: for origin checks, limits and security events."""

    source_ip: str | None = None
    origin: str | None = None


@dataclass(frozen=True)
class KeyRateLimits:
    secret_per_minute: int = 600
    publishable_per_minute: int = 60


def _single_organization_id(claim: Any) -> str:
    """Check 7: exactly one organization, in the `{alias: {"id": ...}}` form."""
    if not isinstance(claim, dict) or len(claim) != 1:
        raise AccessDenied("no_company")
    (entry,) = claim.values()
    org_id = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(org_id, str) or not org_id:
        raise AccessDenied("no_company")
    return org_id


class CredentialResolver:
    def __init__(
        self,
        validator: AccessTokenValidator,
        database: Database,
        clock: Clock,
        limits: KeyRateLimits = KeyRateLimits(),
    ) -> None:
        self._validator = validator
        self._database = database
        self._clock = clock
        self._limits = limits
        self._rate_limiter = FixedWindowRateLimiter(clock)
        self._failures = FailureTracker(clock, FAILURE_THRESHOLD, FAILURE_WINDOW)
        self._companies: TtlCache[str, CompanyStatus] = TtlCache(clock, STATUS_CACHE_TTL)
        self._users: TtlCache[tuple[str, str], CompanyUserStatus] = TtlCache(
            clock, STATUS_CACHE_TTL
        )

    async def resolve(self, credential: str | None, caller: Caller = Caller()) -> Principal:
        try:
            if not credential:
                raise AuthenticationFailed()
            if credential.startswith(API_KEY_PREFIX):
                return await self._api_key(credential, caller)
            return await self._user(await self._validator.validate(credential))
        except AuthenticationFailed:
            await self._count_failure(caller)
            raise

    async def _count_failure(self, caller: Caller) -> None:
        if caller.source_ip is None or not self._failures.failed(caller.source_ip):
            return
        event = SecurityEvent(
            "repeated_authentication_failures",
            None,
            "system",
            None,
            caller.source_ip,
            "failure",
            {
                "failures": self._failures.threshold,
                "window_seconds": int(self._failures.window.total_seconds()),
            },
        )
        async with self._database.platform() as conn:
            await security_events.record(conn, event, self._clock.now())

    async def _key_misuse(
        self, record: auth_lookups.ApiKeyRecord, event_type: str, caller: Caller
    ) -> None:
        event = SecurityEvent(
            event_type,
            record.company_id,
            "api_key",
            str(record.api_key_id),
            caller.source_ip,
            "failure",
        )
        async with self._database.tenant(record.company_id) as conn:
            await security_events.record(conn, event, self._clock.now())

    async def _api_key(self, credential: str, caller: Caller) -> Principal:
        parsed = parse_api_key(credential)
        if parsed is None:  # malformed or bad checksum: no database lookup
            raise AuthenticationFailed()
        async with self._database.auth() as conn:
            record = await auth_lookups.api_key_by_key_id(conn, parsed.key_id)
        if record is None or not hashes_match(record.key_hash, hash_api_key(credential)):
            raise AuthenticationFailed()
        if record.revoked_at is not None:
            await self._key_misuse(record, "api_key_revoked_used", caller)
            raise AuthenticationFailed()
        if record.expires_at <= self._clock.now():
            await self._key_misuse(record, "api_key_expired_used", caller)
            raise AuthenticationFailed("key_expired")
        if record.company_status != "active":
            raise AccessDenied("company_suspended")
        if record.kind == "publishable":
            allowed = {o.lower() for o in record.allowed_origins}
            if caller.origin is None or caller.origin.lower() not in allowed:
                raise AccessDenied("origin_not_allowed")
        self._rate_limit(record)
        await self._touch(record)
        return Principal(
            type="api_key",
            subject=parsed.key_id,
            company_id=record.company_id,
            scopes=frozenset(record.scopes),
            expires_at=record.expires_at,
            record_id=record.api_key_id,
        )

    def _rate_limit(self, record: auth_lookups.ApiKeyRecord) -> None:
        limit = (
            self._limits.publishable_per_minute
            if record.kind == "publishable"
            else self._limits.secret_per_minute
        )
        retry_after = self._rate_limiter.hit(str(record.api_key_id), limit)
        if retry_after is not None:
            raise AppError(
                429,
                "rate_limited",
                "Too many requests for this key",
                headers={"Retry-After": str(retry_after)},
            )

    async def _touch(self, record: auth_lookups.ApiKeyRecord) -> None:
        now = self._clock.now()
        if record.last_used_at is None or now - record.last_used_at >= LAST_USED_RESOLUTION:
            async with self._database.tenant(record.company_id) as conn:
                await auth_lookups.touch_api_key(conn, record.api_key_id, now)

    async def _user(self, token: VerifiedToken) -> Principal:
        roles = known_roles(token.realm, token.claims.get("realm_access"))
        scopes = scopes_for_roles(token.realm, roles)
        if token.realm == "platform":
            return Principal("platform_admin", token.subject, None, scopes, roles, token.expires_at)

        org_id = _single_organization_id(token.claims.get("organization"))
        company = await self._company(org_id)
        if company.status != "active":
            raise AccessDenied("company_suspended")
        user = await self._company_user(company, token.subject)
        if user.status == "disabled":
            raise AuthenticationFailed()
        return Principal(
            "company_user",
            token.subject,
            company.company_id,
            scopes,
            roles,
            token.expires_at,
            user.user_id,
        )

    async def _company(self, org_id: str) -> CompanyStatus:
        company = self._companies.get(org_id)
        if company is None:
            async with self._database.auth() as conn:
                company = await auth_lookups.company_by_organization(conn, org_id)
            if company is None:
                raise AccessDenied("no_company")
            self._companies.put(org_id, company)
        return company

    async def _company_user(self, company: CompanyStatus, subject: str) -> CompanyUserStatus:
        key = (str(company.company_id), subject)
        user = self._users.get(key)
        if user is None:
            async with self._database.auth() as conn:
                user = await auth_lookups.company_user_seen(
                    conn, company.company_id, subject, self._clock.now()
                )
            if user is None:  # not a user of this company: deny by default
                raise AuthenticationFailed()
            self._users.put(key, user)
        return user
