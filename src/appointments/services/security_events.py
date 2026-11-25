"""Security events (BR-24): who did what, when, from where, with which outcome.

Details carry ids, never emails, tokens or secrets.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import insert, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.auth.principal import Principal
from appointments.db.models import SecurityEvent as SecurityEventRow

ActorType = Literal["platform_admin", "company_user", "api_key", "system"]


@dataclass(frozen=True)
class SecurityEvent:
    event_type: str
    company_id: uuid.UUID | None
    actor_type: ActorType
    actor_id: str | None
    source_ip: str | None
    outcome: Literal["success", "failure"] = "success"
    detail: dict[str, Any] = field(default_factory=dict)


def actor_of(principal: Principal) -> tuple[ActorType, str]:
    if principal.type == "platform_admin":
        return "platform_admin", principal.subject
    return principal.type, str(principal.record_id)


def by(
    principal: Principal,
    event_type: str,
    company_id: uuid.UUID | None,
    source_ip: str | None,
    **detail: Any,
) -> SecurityEvent:
    actor_type, actor_id = actor_of(principal)
    return SecurityEvent(event_type, company_id, actor_type, actor_id, source_ip, detail=detail)


async def record(conn: AsyncConnection, event: SecurityEvent, now: datetime) -> None:
    await conn.execute(
        insert(SecurityEventRow).values(
            company_id=event.company_id,
            actor_type=event.actor_type,
            actor_id=event.actor_id,
            event_type=event.event_type,
            outcome=event.outcome,
            source_ip=event.source_ip,
            detail=event.detail,
            created_at=now,
        )
    )


async def list_events(
    conn: AsyncConnection,
    *,
    limit: int,
    after: tuple[Any, ...] | None,
    company_id: uuid.UUID | None = None,
    event_type: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[dict[str, Any]]:
    """Newest first. RLS limits company callers to their own events."""
    row = SecurityEventRow
    query = select(row).order_by(row.created_at.desc(), row.id.desc()).limit(limit)
    if company_id is not None:
        query = query.where(row.company_id == company_id)
    if event_type is not None:
        query = query.where(row.event_type == event_type)
    if since is not None:
        query = query.where(row.created_at >= since)
    if until is not None:
        query = query.where(row.created_at < until)
    if after is not None:
        query = query.where(tuple_(row.created_at, row.id) < tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]
