"""Bootstrap of platform super admins (SPEC Flow E 1, BR-19)."""

from dataclasses import dataclass
from typing import Literal

from appointments.ports.identity_provider import IdentityProviderPort


@dataclass(frozen=True)
class BootstrapResult:
    outcome: Literal["created", "exists"]
    subject: str | None = None


async def bootstrap_platform_admin(
    idp: IdentityProviderPort, email: str, additional: bool
) -> BootstrapResult:
    """No-op if a platform admin exists, unless `additional`; never duplicates an email."""
    admins = await idp.list_platform_admins()
    if any(a.email.lower() == email.lower() for a in admins) or (admins and not additional):
        return BootstrapResult("exists")
    return BootstrapResult("created", await idp.create_platform_admin(email))
