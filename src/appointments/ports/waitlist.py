"""Hook called when an appointment frees capacity (Flow D step 1): `services.waitlist.
Waitlist` offers the slot to the waitlist. It runs inside the transaction that freed the
slot, so a failing hook rolls the release back."""

from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncConnection


class CapacityFreedHook(Protocol):
    async def capacity_freed(self, conn: AsyncConnection, appointment: dict[str, Any]) -> None: ...
