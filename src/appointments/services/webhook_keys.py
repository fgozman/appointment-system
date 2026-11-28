"""Moving webhook signing secrets to a new encryption key (runbook R-07)."""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.crypto import SecretBox
from appointments.db.models import WebhookEndpoint


async def reencrypt_webhook_secrets(conn: AsyncConnection, box: SecretBox) -> int:
    """Re-encrypt every company's secrets that only a previous key opens; returns how many.

    Needs a role that sees every company (`app_jobs`). Rows are locked; one secret no key
    opens raises ValueError, and the caller's transaction rolls everything back.
    """
    rows = await conn.execute(
        select(WebhookEndpoint.id, WebhookEndpoint.secret_ciphertext)
        .order_by(WebhookEndpoint.id)
        .with_for_update()
    )
    changed = 0
    for endpoint_id, sealed in rows:
        try:
            stale = box.needs_reencryption(bytes(sealed))
        except ValueError:
            raise ValueError(
                f"webhook endpoint {endpoint_id}: no configured key opens it"
            ) from None
        if stale:
            await conn.execute(
                update(WebhookEndpoint)
                .where(WebhookEndpoint.id == endpoint_id)
                .values(secret_ciphertext=box.encrypt(box.decrypt(bytes(sealed))))
            )
            changed += 1
    return changed
