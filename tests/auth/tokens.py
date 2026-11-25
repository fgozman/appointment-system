"""Locally signed access tokens and a respx-served JWKS (AGENTS.md "Auth in tests")."""

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
import jwt
import respx
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from tests.fakes.clock import FakeClock

PLATFORM_ISSUER = "https://auth.test/realms/platform"
CUSTOMERS_ISSUER = "https://auth.test/realms/customers"
AUDIENCE = "appointments-api"
ISSUERS = {"platform": PLATFORM_ISSUER, "customers": CUSTOMERS_ISSUER}
DEFAULT_AZP = {"platform": "platform-console", "customers": "admin-console"}

RealmName = Literal["platform", "customers"]
_UNSET: Any = object()


def jwks_url(issuer: str) -> str:
    return f"{issuer}/protocol/openid-connect/certs"


@dataclass
class SigningKey:
    kid: str
    alg: Literal["RS256", "ES256"]
    private_key: Any

    @classmethod
    def rsa(cls, kid: str | None = None) -> "SigningKey":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return cls(kid or f"rsa-{uuid.uuid4().hex[:8]}", "RS256", key)

    @classmethod
    def ec(cls, kid: str | None = None) -> "SigningKey":
        return cls(
            kid or f"ec-{uuid.uuid4().hex[:8]}", "ES256", ec.generate_private_key(ec.SECP256R1())
        )

    def public_jwk(self) -> dict[str, Any]:
        public = self.private_key.public_key()
        algorithm = RSAAlgorithm if self.alg == "RS256" else ECAlgorithm
        jwk: dict[str, Any] = json.loads(algorithm.to_jwk(public))
        return {**jwk, "kid": self.kid, "use": "sig", "alg": self.alg}

    def public_pem(self) -> bytes:
        from cryptography.hazmat.primitives import serialization

        return bytes(
            self.private_key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )


def organization(org_id: str, alias: str = "acme") -> dict[str, dict[str, str]]:
    """The `organization` claim with ids, as the customers realm maps it."""
    return {alias: {"id": org_id}}


@dataclass
class TokenFactory:
    clock: FakeClock
    key: SigningKey = field(default_factory=SigningKey.rsa)

    def make_token(
        self,
        realm: RealmName = "customers",
        roles: tuple[str, ...] = ("company_admin",),
        organization: Any = _UNSET,
        exp: datetime | None = None,
        *,
        sub: str | None = None,
        iat: datetime | None = None,
        nbf: datetime | None = None,
        iss: str | None = None,
        aud: Any = AUDIENCE,
        azp: str | None = None,
        typ: str = "Bearer",
        key: SigningKey | None = None,
        headers: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
        drop: tuple[str, ...] = (),
    ) -> str:
        now = self.clock.now()
        claims: dict[str, Any] = {
            "iss": iss or ISSUERS[realm],
            "sub": sub or str(uuid.uuid4()),
            "aud": aud,
            "azp": azp or DEFAULT_AZP[realm],
            "typ": typ,
            "iat": int((iat or now).timestamp()),
            "exp": int((exp or now + timedelta(minutes=5)).timestamp()),
            "realm_access": {"roles": [*roles, f"default-roles-{realm}"]},
            "jti": str(uuid.uuid4()),
        }
        if nbf is not None:
            claims["nbf"] = int(nbf.timestamp())
        if organization is not _UNSET:
            claims["organization"] = organization
        claims.update(extra or {})
        for name in drop:
            claims.pop(name, None)
        signing = key or self.key
        return jwt.encode(
            claims,
            signing.private_key,
            algorithm=signing.alg,
            headers={"kid": signing.kid, **(headers or {})},
        )


class JwksServer:
    """Serves each issuer's JWKS through respx; keys can be swapped to simulate rotation."""

    def __init__(self, router: respx.MockRouter, keys: list[SigningKey]) -> None:
        self.keys = {issuer: list(keys) for issuer in ISSUERS.values()}
        self.routes = {
            issuer: router.get(jwks_url(issuer)).mock(side_effect=self._responder(issuer))
            for issuer in ISSUERS.values()
        }

    def _responder(self, issuer: str) -> Any:
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"keys": [k.public_jwk() for k in self.keys[issuer]]})

        return respond

    def calls(self, issuer: str = CUSTOMERS_ISSUER) -> int:
        return int(self.routes[issuer].call_count)
