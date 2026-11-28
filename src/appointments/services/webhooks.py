"""Outgoing webhooks (SPEC 10.2): queued per subscribed active endpoint in the transaction
that causes the event, then signed and posted by the worker.

Body `{id, type, created_at, company_id, data}` (compact JSON, sorted keys); headers
`X-Webhook-Id` (the event id, the same on every attempt), `X-Webhook-Timestamp` (Unix
seconds), `X-Webhook-Signature: sha256=<hex HMAC-SHA256(secret, timestamp + "." + body)>`.
A 2xx answer delivers; anything else is retried 1, 2, 4 … 64 minutes later, and the 8th
failed attempt is `dead`. A suspended company's deliveries wait.
"""

import hashlib
import hmac
import json
import logging
import uuid
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, any_, func, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.crypto import SecretBox
from appointments.db.models import Company, WebhookDelivery, WebhookEndpoint
from appointments.errors import AppError, not_found
from appointments.observability import metrics
from appointments.ports.webhooks import WebhookSender, WebhookSendError
from appointments.services import notifications

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 8


def backoff(attempts: int) -> timedelta:
    """Wait after the `attempts`-th failure: 1 minute, doubling."""
    return timedelta(minutes=2 ** (attempts - 1))


async def emit(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    event_type: str,
    data: Mapping[str, Any],
    now: datetime,
) -> uuid.UUID | None:
    endpoints = list(
        await conn.scalars(
            select(WebhookEndpoint.id).where(
                WebhookEndpoint.company_id == company_id,
                WebhookEndpoint.active.is_(True),
                literal(event_type) == any_(WebhookEndpoint.event_types),
            )
        )
    )
    if not endpoints:
        return None
    event_id: uuid.UUID = (await conn.execute(select(func.gen_random_uuid()))).scalar_one()
    payload = {
        "id": str(event_id),
        "type": event_type,
        "created_at": now.isoformat(),
        "company_id": str(company_id),
        "data": dict(data),
    }
    for endpoint_id in endpoints:
        await conn.execute(
            insert(WebhookDelivery).values(
                company_id=company_id,
                endpoint_id=endpoint_id,
                event_id=event_id,
                event_type=event_type,
                payload=payload,
                next_attempt_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    return event_id


async def emit_appointment(
    conn: AsyncConnection, event_type: str, row: Mapping[str, Any], now: datetime
) -> None:
    company = await notifications.company_row(conn, row["company_id"])
    tz = ZoneInfo(company["time_zone"])
    data = {
        "id": str(row["id"]),
        "reference_code": row["reference_code"],
        "status": row["status"],
        "service_id": str(row["service_id"]),
        "resource_id": str(row["resource_id"]),
        "client_id": row["client_id"] and str(row["client_id"]),
        "start": row["period"].lower.astimezone(tz).isoformat(),
        "end": row["period"].upper.astimezone(tz).isoformat(),
        "time_zone": tz.key,
        "cancel_reason": row["cancel_reason"],
        "rescheduled_from_id": row["rescheduled_from_id"] and str(row["rescheduled_from_id"]),
        "version": row["version"],
    }
    await emit(conn, row["company_id"], event_type, data, now)


# --- Delivery (worker) ----------------------------------------------------------------------


async def claim_due(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    query = (
        select(WebhookDelivery.__table__, WebhookEndpoint.url, WebhookEndpoint.secret_ciphertext)
        .join(
            WebhookEndpoint,
            and_(
                WebhookEndpoint.company_id == WebhookDelivery.company_id,
                WebhookEndpoint.id == WebhookDelivery.endpoint_id,
            ),
        )
        .join(Company, Company.id == WebhookDelivery.company_id)
        .where(
            WebhookDelivery.status.in_(("pending", "retrying")),
            WebhookDelivery.next_attempt_at <= now,
            WebhookEndpoint.active.is_(True),
            Company.status == "active",
            WebhookDelivery.id.not_in(skip),
        )
        .order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id)
        .limit(1)
        .with_for_update(of=WebhookDelivery, skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return f"sha256={digest.hexdigest()}"


async def deliver(
    conn: AsyncConnection,
    row: Mapping[str, Any],
    now: datetime,
    sender: WebhookSender,
    box: SecretBox,
) -> str:
    body = json.dumps(row["payload"], separators=(",", ":"), sort_keys=True).encode()
    timestamp = str(int(now.timestamp()))
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Id": str(row["event_id"]),
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": sign(box.decrypt(row["secret_ciphertext"]), timestamp, body),
    }
    attempts = row["attempts"] + 1
    try:
        status = await sender.post(row["url"], body, headers)
        error = None if 200 <= status < 300 else f"HTTP {status}"
    except WebhookSendError:
        error = "network error"
    if error is None:
        changes: dict[str, Any] = {"status": "delivered", "delivered_at": now}
    elif attempts >= MAX_ATTEMPTS:
        changes = {"status": "dead", "last_error": error, "next_attempt_at": None}
        log.warning("webhook dead-lettered", extra={"delivery_id": str(row["id"])})
        metrics.WEBHOOK_DEAD_LETTERS.inc()
    else:
        changes = {
            "status": "retrying",
            "last_error": error,
            "next_attempt_at": now + backoff(attempts),
        }
    await conn.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id == row["id"])
        .values(**changes, attempts=attempts, updated_at=now)
    )
    return str(changes["status"])


async def retry(conn: AsyncConnection, delivery_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """Manual retry of a dead or retrying delivery: due now, attempts counted afresh."""
    query = select(WebhookDelivery).where(WebhookDelivery.id == delivery_id).with_for_update()
    row = (await conn.execute(query)).mappings().one_or_none()
    if row is None:
        raise not_found()
    if row["status"] not in ("dead", "retrying"):
        raise AppError(409, "invalid_transition", f"a {row['status']} delivery is not retried")
    result = await conn.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id == delivery_id)
        .values(status="pending", attempts=0, next_attempt_at=now, updated_at=now)
        .returning(WebhookDelivery)
    )
    return dict(result.mappings().one())


async def emit_offer(
    conn: AsyncConnection,
    event_type: str,
    offer: Mapping[str, Any],
    entry: Mapping[str, Any],
    now: datetime,
) -> None:
    """`waitlist.offer_sent|offer_accepted|offer_expired` (times in the company zone)."""
    company = await notifications.company_row(conn, offer["company_id"])
    tz = ZoneInfo(company["time_zone"])
    data = {
        "id": str(offer["id"]),
        "entry_id": str(offer["entry_id"]),
        "client_id": str(entry["client_id"]),
        "service_id": str(entry["service_id"]),
        "resource_id": str(offer["resource_id"]),
        "start": offer["period"].lower.astimezone(tz).isoformat(),
        "end": offer["period"].upper.astimezone(tz).isoformat(),
        "time_zone": tz.key,
        "status": offer["status"],
        "expires_at": offer["expires_at"].astimezone(tz).isoformat(),
    }
    await emit(conn, offer["company_id"], event_type, data, now)
