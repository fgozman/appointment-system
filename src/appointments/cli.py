"""Admin CLI: `appointments bootstrap-platform-admin --email ops@example.eu [--additional]`
and the job worker `appointments worker [--once]`."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated

import httpx
import typer

from appointments.adapters.keycloak_admin import KeycloakAdmin
from appointments.adapters.system_clock import SystemClock
from appointments.config import IdentityProviderSettings, WorkerSettings, realm_of
from appointments.crypto import SecretBox
from appointments.db.session import create_engine
from appointments.domain.clients import EMAIL_PATTERN
from appointments.ports.identity_provider import IdentityProviderError, IdentityProviderPort
from appointments.services.platform_admins import bootstrap_platform_admin
from appointments.services.webhook_keys import reencrypt_webhook_secrets
from appointments.worker import process

OpenIdentityProvider = Callable[[], AbstractAsyncContextManager[IdentityProviderPort]]


@asynccontextmanager
async def open_keycloak_admin(
    settings: IdentityProviderSettings | None = None,
) -> AsyncIterator[IdentityProviderPort]:
    settings = settings or IdentityProviderSettings()
    async with httpx.AsyncClient() as http:
        yield KeycloakAdmin(
            http,
            base_url=settings.keycloak_admin_url,
            client_id=settings.keycloak_admin_client_id,
            client_secret=settings.keycloak_admin_client_secret,
            platform_realm=realm_of(settings.oidc_platform_issuer),
            customers_realm=realm_of(settings.oidc_customers_issuer),
            clock=SystemClock(),
        )


def _email(value: str) -> str:
    if not EMAIL_PATTERN.match(value):
        raise typer.BadParameter("expected an email address")
    return value


async def reencrypt_all(database_url: str, box: SecretBox) -> int:
    """One transaction over every company (run with the worker's app_jobs connection)."""
    engine = create_engine(database_url)
    try:
        async with engine.begin() as conn:
            return await reencrypt_webhook_secrets(conn, box)
    finally:
        await engine.dispose()


def create_cli(open_identity_provider: OpenIdentityProvider = open_keycloak_admin) -> typer.Typer:
    app = typer.Typer(no_args_is_help=True, add_completion=False)

    @app.callback()
    def main() -> None:
        """Appointment System administration."""

    @app.command("bootstrap-platform-admin")
    def bootstrap(
        email: Annotated[str, typer.Option(callback=_email, help="Email of the new admin")],
        additional: Annotated[
            bool, typer.Option("--additional", help="Add another admin (break-glass)")
        ] = False,
    ) -> None:
        """Create a platform super admin (update password and MFA required at first login)."""

        async def run() -> None:
            async with open_identity_provider() as idp:
                result = await bootstrap_platform_admin(idp, email, additional)
            if result.outcome == "exists":
                typer.echo("A platform admin already exists; nothing to do (use --additional).")
            else:
                typer.echo(f"Created platform admin {result.subject}; an invitation was emailed.")

        try:
            asyncio.run(run())
        except IdentityProviderError as exc:
            typer.echo(f"The identity provider refused the request: {exc}", err=True)
            raise typer.Exit(1) from None

    @app.command("worker")
    def worker(
        once: Annotated[
            bool, typer.Option("--once", help="Run every job until idle, then exit")
        ] = False,
    ) -> None:
        """Run the job worker (reminders, notifications); DATABASE_URL connects as app_jobs."""
        asyncio.run(process.run(WorkerSettings(), once))

    @app.command("reencrypt-webhook-secrets")
    def reencrypt() -> None:
        """Move every webhook signing secret to WEBHOOK_SECRET_ENCRYPTION_KEY (runbook R-07);
        WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS holds the old key."""
        settings = WorkerSettings()
        if not settings.webhook_secret_encryption_key:
            typer.echo("WEBHOOK_SECRET_ENCRYPTION_KEY is not set", err=True)
            raise typer.Exit(1)
        box = SecretBox.from_base64(
            settings.webhook_secret_encryption_key,
            previous=settings.webhook_secret_encryption_key_previous,
        )
        changed = asyncio.run(reencrypt_all(settings.database_url, box))
        typer.echo(f"Re-encrypted {changed} webhook signing secrets.")

    return app


def main() -> None:  # console script entry point
    create_cli()()
