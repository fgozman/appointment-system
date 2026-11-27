"""Client messages about an appointment (SPEC 9): placeholder values from the appointment,
its service, resource and location, queued through the notification outbox."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Location, Resource, ScheduleBlock, Service
from appointments.domain.notifications import Route
from appointments.domain.templates import fee_text, local_time
from appointments.services import notifications
from appointments.services.notifications import Message


@dataclass(frozen=True)
class Notices:
    """Links in messages point at `public_base_url` (DEPLOYMENT.md 6.1 `PUBLIC_BASE_URL`)."""

    public_base_url: str

    def link(self, reference_code: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/v1/appointments/by-reference/{reference_code}"

    async def message(
        self, conn: AsyncConnection, key: str, appointment: Mapping[str, Any]
    ) -> Message:
        values, sensitive = await self._values(
            conn,
            appointment["company_id"],
            appointment["service_id"],
            appointment["resource_id"],
            appointment["period"].lower,
            fee_text(appointment["fee_amount"], appointment["fee_currency"]),
            appointment["reference_code"],
        )
        return Message(
            key,
            values,
            sensitive=sensitive,
            appointment_id=appointment["id"],
            detail={"appointment_id": str(appointment["id"])},
        )

    async def offer_message(
        self, conn: AsyncConnection, key: str, offer: Mapping[str, Any], service_id: uuid.UUID
    ) -> Message:
        """`waitlist_offer` / `waitlist_offer_taken`: the offered slot with the service's
        current fee and the offer deadline (local time and zone)."""
        service = await _one(conn, Service, service_id)
        values, sensitive = await self._values(
            conn,
            offer["company_id"],
            service_id,
            offer["resource_id"],
            offer["period"].lower,
            fee_text(service["fee_amount"], service["fee_currency"]),
            "",
        )
        values["offer_deadline"] = (
            f"{local_time(offer['expires_at'], ZoneInfo(values['time_zone']))} "
            f"({values['time_zone']})"
        )
        return Message(
            key,
            values,
            sensitive=sensitive,
            appointment_id=offer["hold_id"],
            waitlist_offer_id=offer["id"],
            detail={"waitlist_offer_id": str(offer["id"])},
        )

    async def _values(
        self,
        conn: AsyncConnection,
        company_id: uuid.UUID,
        service_id: uuid.UUID,
        resource_id: uuid.UUID,
        start: datetime,
        fee: str,
        reference_code: str,
    ) -> tuple[dict[str, str], bool]:
        """Placeholder values of a slot (SPEC 9) and whether its service is sensitive."""
        company = await notifications.company_row(conn, company_id)
        service = await _one(conn, Service, service_id)
        resource = await _one(conn, Resource, resource_id)
        tz = ZoneInfo(company["time_zone"])
        link = self.link(reference_code) if reference_code else ""
        values = {
            "company": company["name"],
            "service": service["name"],
            "resource": resource["name"],
            "start_local": local_time(start, tz),
            "time_zone": tz.key,
            "location": await _location(conn, resource, start, tz),
            "fee": fee,
            "reference_code": reference_code,
            "cancel_link": link,
            "reschedule_link": link,
        }
        return values, service["sensitive"]

    async def entry_message(
        self, conn: AsyncConnection, key: str, entry: Mapping[str, Any]
    ) -> Message:
        """`waitlist_joined` / `waitlist_expired`: the service and the wanted range."""
        company = await notifications.company_row(conn, entry["company_id"])
        service = await _one(conn, Service, entry["service_id"])
        tz = ZoneInfo(company["time_zone"])
        values = {
            "company": company["name"],
            "service": service["name"],
            "time_zone": tz.key,
            "waitlist_from": local_time(entry["wanted"].lower, tz),
            "waitlist_until": local_time(entry["expires_at"], tz),
        }
        detail = {"waitlist_entry_id": str(entry["id"])}
        return Message(key, values, sensitive=service["sensitive"], detail=detail)

    async def notify_entry(
        self, conn: AsyncConnection, key: str, entry: Mapping[str, Any], now: datetime
    ) -> uuid.UUID | None:
        message = await self.entry_message(conn, key, entry)
        return await notifications.notify_client(conn, entry["client_id"], message, now)

    async def notify(
        self, conn: AsyncConnection, key: str, appointment: Mapping[str, Any], now: datetime
    ) -> uuid.UUID | None:
        """Preferred channel and fallback order with consent (BR-12)."""
        if appointment["client_id"] is None:
            return None
        message = await self.message(conn, key, appointment)
        return await notifications.notify_client(conn, appointment["client_id"], message, now)

    async def reply(
        self,
        conn: AsyncConnection,
        key: str,
        appointment: Mapping[str, Any],
        route: Route,
        now: datetime,
    ) -> uuid.UUID:
        """On the channel the client wrote from."""
        message = await self.message(conn, key, appointment)
        return await notifications.reply_to_client(
            conn, appointment["client_id"], route, message, now
        )


async def _one(conn: AsyncConnection, model: Any, row_id: uuid.UUID) -> dict[str, Any]:
    return dict((await conn.execute(select(model).where(model.id == row_id))).mappings().one())


async def _location(
    conn: AsyncConnection, resource: Mapping[str, Any], start: datetime, tz: ZoneInfo
) -> str:
    """The resource's default location, else the schedule block's at the start (BR-18)."""
    location_id = resource["default_location_id"]
    if location_id is None:
        local = start.astimezone(tz)
        minute = local.hour * 60 + local.minute
        location_id = await conn.scalar(
            select(ScheduleBlock.location_id).where(
                ScheduleBlock.resource_id == resource["id"],
                ScheduleBlock.weekday == local.isoweekday(),
                ScheduleBlock.minutes.contains(minute),
                ScheduleBlock.valid.contains(local.date()),
            )
        )
    if location_id is None:
        return ""
    location = await _one(conn, Location, location_id)
    return ", ".join(p for p in (location["name"], location["address"]) if p)
