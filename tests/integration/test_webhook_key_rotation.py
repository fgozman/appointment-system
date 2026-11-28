"""R-07 (Phase 10): `reencrypt_webhook_secrets` moves every company's webhook signing secret
to the current WEBHOOK_SECRET_ENCRYPTION_KEY, as the worker's `app_jobs` role, at once."""

import base64
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.crypto import SecretBox
from appointments.services.webhook_keys import reencrypt_webhook_secrets
from tests.integration import factories

OLD = base64.b64encode(bytes(range(32))).decode()
NEW = base64.b64encode(bytes(range(32, 64))).decode()


async def _endpoint(conn: AsyncConnection, company_id: uuid.UUID, sealed: bytes) -> uuid.UUID:
    row = await conn.execute(
        text(
            "INSERT INTO webhook_endpoints (company_id, url, secret_ciphertext, event_types) "
            "VALUES (:c, 'https://hooks.example.eu/x', :s, ARRAY['appointment.booked']) "
            "RETURNING id"
        ),
        {"c": company_id, "s": sealed},
    )
    return uuid.UUID(str(row.scalar_one()))


async def _secrets(conn: AsyncConnection) -> dict[uuid.UUID, bytes]:
    rows = await conn.execute(text("SELECT id, secret_ciphertext FROM webhook_endpoints"))
    return {r.id: bytes(r.secret_ciphertext) for r in rows}


async def test_P10_every_company_secret_moves_to_the_new_key(
    db_connection: AsyncConnection,
) -> None:
    old = SecretBox.from_base64(OLD)
    a = await factories.create_company(db_connection)
    b = await factories.create_company(db_connection)
    ids = {
        await _endpoint(db_connection, a, old.encrypt("whsec_a")): "whsec_a",
        await _endpoint(db_connection, b, old.encrypt("whsec_b")): "whsec_b",
    }
    await db_connection.execute(text("SET LOCAL ROLE app_jobs"))

    changed = await reencrypt_webhook_secrets(
        db_connection, SecretBox.from_base64(NEW, previous=OLD)
    )

    assert changed == 2
    new_only = SecretBox.from_base64(NEW)
    secrets = await _secrets(db_connection)
    assert {i: new_only.decrypt(secrets[i]) for i in ids} == ids
    again = await reencrypt_webhook_secrets(db_connection, SecretBox.from_base64(NEW, previous=OLD))
    assert again == 0  # idempotent


async def test_P10_an_undecryptable_secret_stops_the_whole_rotation(
    db_connection: AsyncConnection,
) -> None:
    company = await factories.create_company(db_connection)
    good = await _endpoint(db_connection, company, SecretBox.from_base64(OLD).encrypt("whsec_ok"))
    await _endpoint(db_connection, company, b"\x00" * 40)
    before = await _secrets(db_connection)
    with pytest.raises(ValueError, match="webhook endpoint"):
        async with db_connection.begin_nested():
            await reencrypt_webhook_secrets(db_connection, SecretBox.from_base64(NEW, previous=OLD))
    assert (await _secrets(db_connection))[good] == before[good]
