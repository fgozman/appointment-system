"""The authenticated caller of a request (SPEC 3 "Principal", 10.4 check 8)."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from appointments.db.tenancy import Actor

PrincipalType = Literal["platform_admin", "company_user", "api_key"]
Scope = Literal["platform", "admin", "staff", "booking", "conversation"]

ROLE_SCOPES: dict[str, dict[str, frozenset[str]]] = {
    "platform": {"platform_admin": frozenset({"platform"})},
    "customers": {
        "company_admin": frozenset({"admin", "staff", "booking", "conversation"}),
        "staff": frozenset({"staff"}),
    },
}


def known_roles(realm: str, realm_access: object) -> tuple[str, ...]:
    """The realm's application roles found in `realm_access.roles`, sorted."""
    roles = realm_access.get("roles") if isinstance(realm_access, dict) else None
    if not isinstance(roles, list):
        return ()
    return tuple(sorted({r for r in roles if isinstance(r, str) and r in ROLE_SCOPES[realm]}))


def scopes_for_roles(realm: str, roles: tuple[str, ...]) -> frozenset[str]:
    return frozenset().union(*(ROLE_SCOPES[realm][role] for role in roles))


@dataclass(frozen=True)
class Principal:
    type: PrincipalType
    subject: str  # token `sub`, or the API key's public key id
    company_id: uuid.UUID | None
    scopes: frozenset[str]
    roles: tuple[str, ...] = ()
    expires_at: datetime | None = None
    record_id: uuid.UUID | None = None  # company_users.id or api_keys.id

    @property
    def is_user(self) -> bool:
        return self.type != "api_key"

    @property
    def actor(self) -> Actor:
        """Audit actor for `appointment_events` (SPEC 11.3)."""
        if self.type == "api_key":
            return Actor("api_key", str(self.record_id), "api")
        return Actor("company_user", str(self.record_id), "api")
