"""Client standing under the no-show policy (BR-15), computed from the client's marked
appointments at `now`. `clients.restriction` only stores a staff clearing
(`{"cleared_at": ...}`): marks recorded at or before it (`outcome_marked_at`, else
`cancelled_at`, else the start) no longer count."""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Client, Company, Service
from appointments.domain import no_shows
from appointments.domain.no_shows import Mark, Standing
from appointments.domain.policies import effective_policy
from appointments.errors import AppError, not_found

PREPAID = ("partly_paid", "paid")


async def marks(
    conn: AsyncConnection, client_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[Mark]]:
    """The clients' `no_show` and `cancelled` appointments with their effective cutoff."""
    a, s, c = Appointment, Service, Company
    cutoff = func.coalesce(s.cancellation_cutoff_minutes, c.cancellation_cutoff_minutes)
    query = (
        select(
            a.client_id,
            a.period,
            a.status,
            a.payment_status,
            a.outcome_excused_at,
            a.cancel_reason,
            a.cancelled_at,
            a.outcome_marked_at,
            cutoff.label("cutoff"),
        )
        .join(s, s.id == a.service_id)
        .join(c, c.id == a.company_id)
        .where(a.client_id.in_(list(client_ids)), a.status.in_(("no_show", "cancelled")))
    )
    found: dict[uuid.UUID, list[Mark]] = defaultdict(list)
    for row in await conn.execute(query):
        found[row.client_id].append(
            Mark(
                start=row.period.lower,
                status=row.status,
                prepaid=row.payment_status in PREPAID,
                excused=row.outcome_excused_at is not None,
                cancel_reason=row.cancel_reason,
                cancelled_at=row.cancelled_at,
                cutoff_minutes=row.cutoff,
                marked_at=row.outcome_marked_at or row.cancelled_at,
            )
        )
    return found


def cleared_at(client: Mapping[str, Any]) -> datetime | None:
    value = (client.get("restriction") or {}).get("cleared_at")
    return None if value is None else datetime.fromisoformat(value)


async def evaluate(
    conn: AsyncConnection,
    clients: Sequence[Mapping[str, Any]],
    policy: Mapping[str, Any],
    tz: ZoneInfo,
    now: datetime,
) -> dict[uuid.UUID, Standing]:
    found = await marks(conn, (c["id"] for c in clients))
    return {
        c["id"]: no_shows.standing(found.get(c["id"], []), policy, now, tz, cleared_at(c))
        for c in clients
    }


async def standing_of(
    conn: AsyncConnection,
    client: Mapping[str, Any],
    policy: Mapping[str, Any],
    tz: ZoneInfo,
    now: datetime,
) -> Standing:
    return (await evaluate(conn, [client], policy, tz, now))[client["id"]]


async def client_standing(
    conn: AsyncConnection, client_id: uuid.UUID, now: datetime, service_id: uuid.UUID | None = None
) -> Standing:
    """The policy of `service_id` (effective), else the company default; for the session
    greeting and session start (Flow A 1, Phase 8)."""
    client = dict(
        (await conn.execute(select(Client).where(Client.id == client_id))).mappings().one()
    )
    company = dict(
        (await conn.execute(select(Company).where(Company.id == client["company_id"])))
        .mappings()
        .one()
    )
    policy = company["no_show_policy"]
    if service_id is not None:
        service = dict(
            (await conn.execute(select(Service).where(Service.id == service_id))).mappings().one()
        )
        policy = effective_policy(company, service).no_show_policy
    return await standing_of(conn, client, policy, ZoneInfo(company["time_zone"]), now)


def check_not_blocked(found: Standing) -> None:
    if found.action == "block":
        raise AppError(
            422,
            "client_restricted",
            "online booking is blocked for this client",
            {"instructions": found.instructions},
        )


async def clear(
    conn: AsyncConnection, client_id: uuid.UUID, excuse: Sequence[uuid.UUID], now: datetime
) -> None:
    """Staff clear the restriction (marks so far stop counting) and optionally excuse
    no-shows of this client; anything else to excuse → 422."""
    result = await conn.execute(
        update(Client)
        .where(Client.id == client_id)
        .values(restriction={"cleared_at": now.isoformat()}, restricted_until=None, updated_at=now)
        .returning(Client.id)
    )
    if result.scalar_one_or_none() is None:
        raise not_found()
    if not excuse:
        return
    excused = await conn.execute(
        update(Appointment)
        .where(
            Appointment.id.in_(excuse),
            Appointment.client_id == client_id,
            Appointment.status == "no_show",
        )
        .values(outcome_excused_at=now, updated_at=now)
        .returning(Appointment.id)
    )
    if len(excused.all()) != len(set(excuse)):
        raise AppError(422, "invalid_request", "only this client's no-shows can be excused")
