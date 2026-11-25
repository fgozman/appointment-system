"""T-P2-05: a key reused on another method or path is a mismatch too (decided in Phase 2)."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.services import idempotency
from tests.integration import factories

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(("method", "path"), [("POST", "/v1/other"), ("PUT", "/v1/things")])
async def test_T_P2_05_same_key_on_another_route_is_a_mismatch(
    db_connection: AsyncConnection, method: str, path: str
) -> None:
    company = await factories.create_company(db_connection)
    key, body_hash = uuid.uuid4(), idempotency.body_hash({"a": 1})
    original = idempotency.IdempotentRequest(key, "POST", "/v1/things", body_hash)
    await idempotency.save(
        db_connection, company, original, idempotency.StoredResponse(201, {"id": "x"}), NOW
    )
    with pytest.raises(idempotency.IdempotencyMismatchError):
        await idempotency.find(
            db_connection, idempotency.IdempotentRequest(key, method, path, body_hash), NOW
        )
