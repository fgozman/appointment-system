"""Shared setup for Staff API tests (SPEC 10.2 Staff, Phase 6).

The API clock is Monday 2 March 2026 09:00 UTC (11:00 in Europe/Bucharest), as in
`tests/api/booking.py`; `MONDAY` appointments at 09:00 local have already started.
"""

import json
import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text

from tests.api.booking import Desk, make_desk

MONDAY = date(2026, 3, 2)


@pytest.fixture
async def staff(desk: Desk) -> dict[str, str]:
    """Headers of a signed-in `staff` user (scope `staff` only)."""
    subject = await desk.tenant.add_user(("staff",))
    return desk.tenant.headers(("staff",), sub=subject)


async def set_no_show_policy(desk: Desk, **changes: Any) -> None:
    await desk.conn.execute(
        text(
            "UPDATE companies SET no_show_policy = no_show_policy || CAST(:p AS jsonb) "
            "WHERE id = :c"
        ),
        {"p": json.dumps(changes), "c": desk.tenant.company_id},
    )


async def webhook_types(desk: Desk) -> list[str]:
    rows = await desk.conn.execute(
        text("SELECT event_type FROM webhook_deliveries WHERE company_id = :c ORDER BY event_type"),
        {"c": desk.tenant.company_id},
    )
    return [r.event_type for r in rows]


async def subscribe(desk: Desk, *event_types: str) -> uuid.UUID:
    endpoint_id = await desk.conn.scalar(
        text(
            "INSERT INTO webhook_endpoints (company_id, url, secret_ciphertext, event_types) "
            "VALUES (:c, 'https://hooks.example.eu/in', :s, :t) RETURNING id"
        ),
        {"c": desk.tenant.company_id, "s": b"\x00", "t": list(event_types)},
    )
    assert isinstance(endpoint_id, uuid.UUID)
    return endpoint_id


__all__ = ["make_desk"]
