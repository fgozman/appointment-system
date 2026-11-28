"""Access token validation: checks 1-7 of SPEC 10.4.

The signature and claims are verified by PyJWT; the time claims are checked here against
the injected `Clock` with a fixed 60 s leeway (never widen it).
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from jwt.exceptions import InvalidTokenError, PyJWKError

from appointments.auth.errors import AuthenticationFailed
from appointments.ports.clock import Clock
from appointments.ports.jwks import JwksSource

logger = logging.getLogger(__name__)

LEEWAY = timedelta(seconds=60)
ACCESS_TOKEN_TYP = "Bearer"  # noqa: S105  # nosec B105 - Keycloak token kind, not a secret
RealmName = Literal["platform", "customers"]


@dataclass(frozen=True)
class RealmConfig:
    name: RealmName
    issuer: str
    allowed_clients: frozenset[str]
    jwks: JwksSource


@dataclass(frozen=True)
class VerifiedToken:
    realm: RealmName
    subject: str
    expires_at: datetime
    claims: dict[str, Any]


def _reject(reason: str) -> AuthenticationFailed:
    logger.info("access token rejected", extra={"reason": reason})
    return AuthenticationFailed("unauthorized")


def _timestamp(claims: dict[str, Any], name: str) -> datetime | None:
    value = claims.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _reject(f"{name} not numeric")
    return datetime.fromtimestamp(value, UTC)


class AccessTokenValidator:
    def __init__(
        self,
        realms: Sequence[RealmConfig],
        audience: str,
        allowed_algs: frozenset[str],
        clock: Clock,
    ) -> None:
        self._realms = {realm.issuer: realm for realm in realms}
        self._audience = audience
        self._allowed_algs = allowed_algs
        self._clock = clock

    async def validate(self, token: str) -> VerifiedToken:
        try:
            header = jwt.get_unverified_header(token)
            unverified = jwt.decode(token, options={"verify_signature": False})
        except InvalidTokenError:
            raise _reject("malformed") from None
        alg, kid, issuer = header.get("alg"), header.get("kid"), unverified.get("iss")
        if (
            not isinstance(alg, str) or alg not in self._allowed_algs
        ):  # check 1: rejects none, HS* and anything else
            raise _reject("algorithm not allowed")
        if not isinstance(kid, str) or not kid:
            raise _reject("no kid")
        realm = self._realms.get(issuer) if isinstance(issuer, str) else None  # check 3
        if realm is None:
            raise _reject("unknown issuer")
        claims = await self._verify_signature(token, realm, alg, kid)
        expires_at = self._check_times(claims)
        return self._check_claims(claims, realm, expires_at)

    async def _verify_signature(
        self, token: str, realm: RealmConfig, alg: str, kid: str
    ) -> dict[str, Any]:
        key = await realm.jwks.get_signing_key(kid)  # check 2
        if key is None:
            raise _reject("unknown kid")
        if key.algorithm_name != alg:
            raise _reject("algorithm does not match key")
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[alg],
                audience=self._audience,  # check 4: aud
                issuer=realm.issuer,
                options={
                    "require": ["iss", "aud", "sub", "exp"],
                    "verify_exp": False,  # check 5 runs on the injected clock below
                    "verify_nbf": False,
                    "verify_iat": False,
                },
            )
        except (InvalidTokenError, PyJWKError):
            raise _reject("signature or claims invalid") from None
        return claims

    def _check_times(self, claims: dict[str, Any]) -> datetime:
        now = self._clock.now()
        exp = _timestamp(claims, "exp")
        nbf = _timestamp(claims, "nbf")
        iat = _timestamp(claims, "iat")
        if exp is None:
            raise _reject("no exp")
        if now > exp + LEEWAY:
            raise AuthenticationFailed("token_expired")
        for not_before in (nbf, iat):
            if not_before is not None and now < not_before - LEEWAY:
                raise AuthenticationFailed("token_expired")
        return exp

    def _check_claims(
        self, claims: dict[str, Any], realm: RealmConfig, expires_at: datetime
    ) -> VerifiedToken:
        if claims.get("azp") not in realm.allowed_clients:  # check 4: azp
            raise _reject("unknown azp")
        if claims.get("typ") != ACCESS_TOKEN_TYP:  # check 6: access tokens only
            raise _reject("not an access token")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:  # check 7
            raise _reject("no sub")
        return VerifiedToken(realm.name, subject, expires_at, claims)
