"""The identity provider's admin API (SPEC 4.3). Keycloak in production, a fake in tests."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class IdentityProviderError(Exception):
    """The identity provider refused or failed an admin call."""


@dataclass(frozen=True)
class IdpUser:
    id: str
    email: str


@runtime_checkable
class IdentityProviderPort(Protocol):
    async def create_organization(self, name: str, alias: str) -> str:
        """Create a `customers` organization; returns its id."""
        ...

    async def invite_user(self, organization_id: str, email: str, roles: Sequence[str]) -> str:
        """Create (or reuse) the user, grant `roles`, add them to the organization and email
        the invitation (set password, verify email). Returns the user's subject id."""
        ...

    async def set_roles(self, user_id: str, roles: Sequence[str]) -> None:
        """Make the user's application roles exactly `roles`."""
        ...

    async def disable_user(self, user_id: str) -> None: ...

    async def enable_user(self, user_id: str) -> None: ...

    async def remove_member(self, organization_id: str, user_id: str) -> None: ...

    async def create_platform_admin(self, email: str) -> str:
        """Create a `platform` realm user with role `platform_admin` and required actions
        update password and configure MFA; email them. Returns the subject id."""
        ...

    async def list_platform_admins(self) -> list[IdpUser]: ...
