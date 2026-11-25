"""Hook called when an appointment frees capacity (Flow D step 1); Phase 7 matches the
waitlist. It runs inside the transaction that freed the slot."""

from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncConnection


class CapacityFreedHook(Protocol):
    async def capacity_freed(self, conn: AsyncConnection, appointment: dict[str, Any]) -> None: ...


class NoWaitlist:
    """Until Phase 7: freed capacity simply becomes public."""

    async def capacity_freed(self, conn: AsyncConnection, appointment: dict[str, Any]) -> None:
        return None
