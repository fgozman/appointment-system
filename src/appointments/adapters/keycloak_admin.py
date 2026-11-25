"""Keycloak admin REST API behind `IdentityProviderPort` (SPEC 4.3, DEPLOYMENT.md 8).

Authenticates per realm with the confidential service-account client `appointments-admin`
(client credentials). Admin tokens are cached until 30 s before they expire.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import httpx

from appointments.ports.clock import Clock
from appointments.ports.identity_provider import IdentityProviderError, IdpUser

logger = logging.getLogger(__name__)

APPLICATION_ROLES = frozenset({"company_admin", "staff", "platform_admin"})
INVITE_ACTIONS = ["UPDATE_PASSWORD", "VERIFY_EMAIL"]
PLATFORM_ADMIN_ACTIONS = ["UPDATE_PASSWORD", "CONFIGURE_TOTP"]
TOKEN_REFRESH_MARGIN = timedelta(seconds=30)
TIMEOUT_SECONDS = 10.0


class KeycloakAdmin:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        base_url: str,
        client_id: str,
        client_secret: str,
        platform_realm: str,
        customers_realm: str,
        clock: Clock,
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret
        self._platform = platform_realm
        self._customers = customers_realm
        self._clock = clock
        self._tokens: dict[str, tuple[str, datetime]] = {}

    # --- port ---------------------------------------------------------------------------

    async def create_organization(self, name: str, alias: str) -> str:
        response = await self._call(
            "POST",
            self._customers,
            "/organizations",
            json={"name": name, "alias": alias, "enabled": True},
        )
        return _created_id(response)

    async def invite_user(self, organization_id: str, email: str, roles: Sequence[str]) -> str:
        realm = self._customers
        user_id = await self._create_or_find_user(realm, email, INVITE_ACTIONS)
        await self._add_roles(realm, user_id, roles)
        await self._call("POST", realm, f"/organizations/{organization_id}/members", json=user_id)
        await self._call(
            "PUT", realm, f"/users/{user_id}/execute-actions-email", json=INVITE_ACTIONS
        )
        return user_id

    async def set_roles(self, user_id: str, roles: Sequence[str]) -> None:
        realm = self._customers
        path = f"/users/{user_id}/role-mappings/realm"
        current = (await self._call("GET", realm, path)).json()
        current_app = {r["name"]: r for r in current if r.get("name") in APPLICATION_ROLES}
        wanted = set(roles)
        missing = [name for name in sorted(wanted) if name not in current_app]
        extra = [role for name, role in current_app.items() if name not in wanted]
        if missing:
            await self._add_roles(realm, user_id, missing)
        if extra:
            await self._call(
                "DELETE", realm, path, json=[{"id": r["id"], "name": r["name"]} for r in extra]
            )

    async def disable_user(self, user_id: str) -> None:
        await self._call("PUT", self._customers, f"/users/{user_id}", json={"enabled": False})

    async def enable_user(self, user_id: str) -> None:
        await self._call("PUT", self._customers, f"/users/{user_id}", json={"enabled": True})

    async def remove_member(self, organization_id: str, user_id: str) -> None:
        await self._call(
            "DELETE", self._customers, f"/organizations/{organization_id}/members/{user_id}"
        )

    async def create_platform_admin(self, email: str) -> str:
        realm = self._platform
        user_id = await self._create_or_find_user(realm, email, PLATFORM_ADMIN_ACTIONS)
        await self._add_roles(realm, user_id, ["platform_admin"])
        await self._call(
            "PUT", realm, f"/users/{user_id}/execute-actions-email", json=PLATFORM_ADMIN_ACTIONS
        )
        return user_id

    async def list_platform_admins(self) -> list[IdpUser]:
        """The platform realm holds only operators (BR-19), so listing its users and checking
        their roles stays small and needs only `view-users` (role member lists need
        `view-realm`)."""
        realm = self._platform
        users = (await self._call("GET", realm, "/users", params={"max": "1000"})).json()
        admins = []
        for user in users:
            path = f"/users/{user['id']}/role-mappings/realm/composite"
            roles = {r["name"] for r in (await self._call("GET", realm, path)).json()}
            if "platform_admin" in roles:
                admins.append(IdpUser(user["id"], user.get("email", "")))
        return admins

    # --- helpers ------------------------------------------------------------------------

    async def _create_or_find_user(self, realm: str, email: str, actions: list[str]) -> str:
        body = {
            "username": email,
            "email": email,
            "enabled": True,
            "emailVerified": False,
            "requiredActions": actions,
        }
        response = await self._call("POST", realm, "/users", json=body, accept=(409,))
        if response.status_code != 409:
            return _created_id(response)
        found = await self._call("GET", realm, "/users", params={"email": email, "exact": "true"})
        users = found.json()
        if not users:
            raise IdentityProviderError("user exists but cannot be found by email")
        return str(users[0]["id"])

    async def _add_roles(self, realm: str, user_id: str, roles: Sequence[str]) -> None:
        """Roles are looked up among those the service account may map to this user, which
        needs only `manage-users` (reading `/roles/{name}` would need `view-realm`)."""
        if not roles:
            return
        path = f"/users/{user_id}/role-mappings/realm"
        available = {
            r["name"]: r for r in (await self._call("GET", realm, f"{path}/available")).json()
        }
        missing = [name for name in roles if name not in available]
        if missing:
            raise IdentityProviderError(f"roles not assignable: {', '.join(missing)}")
        body = [{"id": available[n]["id"], "name": n} for n in roles]
        await self._call("POST", realm, path, json=body)

    async def _token(self, realm: str) -> str:
        cached = self._tokens.get(realm)
        now = self._clock.now()
        if cached and now < cached[1]:
            return cached[0]
        try:
            response = await self._http.post(
                f"{self._base}/realms/{realm}/protocol/openid-connect/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                },
                timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            payload = response.json()
            token = str(payload["access_token"])
            expires_in = int(payload.get("expires_in", 60))
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise IdentityProviderError(f"admin token for realm {realm} failed") from exc
        self._tokens[realm] = (token, now + timedelta(seconds=expires_in) - TOKEN_REFRESH_MARGIN)
        return token

    async def _call(
        self,
        method: str,
        realm: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        accept: tuple[int, ...] = (),
    ) -> httpx.Response:
        token = await self._token(realm)
        try:
            response = await self._http.request(
                method,
                f"{self._base}/admin/realms/{realm}{path}",
                json=json,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
                timeout=TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise IdentityProviderError(f"{method} {path} failed: {type(exc).__name__}") from exc
        if response.status_code in accept:
            return response
        if response.is_error:
            logger.warning(
                "identity provider call failed",
                extra={"method": method, "path": path, "status": response.status_code},
            )
            raise IdentityProviderError(f"{method} {path} returned {response.status_code}")
        return response


def _created_id(response: httpx.Response) -> str:
    location = str(response.headers.get("Location", ""))
    created = location.rstrip("/").rsplit("/", 1)[-1]
    if response.status_code != 201 or not created:
        raise IdentityProviderError("identity provider did not return a created resource")
    return created
