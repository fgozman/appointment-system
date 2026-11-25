import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field

from appointments.ports.identity_provider import IdentityProviderError, IdpUser


@dataclass
class FakeIdpUser:
    id: str
    email: str
    realm: str
    roles: set[str]
    enabled: bool = True
    required_actions: tuple[str, ...] = ()
    organizations: set[str] = field(default_factory=set)


class FakeIdentityProvider:
    """Records admin calls and keeps users and organizations in memory."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.organizations: dict[str, dict[str, str]] = {}
        self.users: dict[str, FakeIdpUser] = {}
        self.fail = False
        self._ids = itertools.count(1)

    def _record(self, name: str, *args: object) -> None:
        if self.fail:
            raise IdentityProviderError(f"{name} failed")
        self.calls.append((name, args))

    def call_names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def _user(self, user_id: str) -> FakeIdpUser:
        """Users seeded straight into the database exist in the IdP too."""
        if user_id not in self.users:
            self.users[user_id] = FakeIdpUser(user_id, f"{user_id}@seeded.test", "customers", set())
        return self.users[user_id]

    def by_email(self, email: str) -> FakeIdpUser:
        return next(u for u in self.users.values() if u.email == email)

    async def create_organization(self, name: str, alias: str) -> str:
        self._record("create_organization", name, alias)
        org_id = f"org-{next(self._ids)}"
        self.organizations[org_id] = {"name": name, "alias": alias}
        return org_id

    async def invite_user(self, organization_id: str, email: str, roles: Sequence[str]) -> str:
        self._record("invite_user", organization_id, email, tuple(roles))
        user = FakeIdpUser(
            f"user-{next(self._ids)}",
            email,
            "customers",
            set(roles),
            required_actions=("UPDATE_PASSWORD", "VERIFY_EMAIL"),
            organizations={organization_id},
        )
        self.users[user.id] = user
        return user.id

    async def set_roles(self, user_id: str, roles: Sequence[str]) -> None:
        self._record("set_roles", user_id, tuple(roles))
        self._user(user_id).roles = set(roles)

    async def disable_user(self, user_id: str) -> None:
        self._record("disable_user", user_id)
        self._user(user_id).enabled = False

    async def enable_user(self, user_id: str) -> None:
        self._record("enable_user", user_id)
        self._user(user_id).enabled = True

    async def remove_member(self, organization_id: str, user_id: str) -> None:
        self._record("remove_member", organization_id, user_id)
        self._user(user_id).organizations.discard(organization_id)

    async def create_platform_admin(self, email: str) -> str:
        self._record("create_platform_admin", email)
        user = FakeIdpUser(
            f"admin-{next(self._ids)}",
            email,
            "platform",
            {"platform_admin"},
            required_actions=("UPDATE_PASSWORD", "CONFIGURE_TOTP"),
        )
        self.users[user.id] = user
        return user.id

    async def list_platform_admins(self) -> list[IdpUser]:
        self._record("list_platform_admins")
        return [
            IdpUser(u.id, u.email)
            for u in self.users.values()
            if u.realm == "platform" and "platform_admin" in u.roles
        ]
