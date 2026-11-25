from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection


class RecordingWaitlist:
    """Records freed appointments; `failing = True` raises to test atomicity."""

    def __init__(self) -> None:
        self.freed: list[dict[str, Any]] = []
        self.failing = False

    async def capacity_freed(self, conn: AsyncConnection, appointment: dict[str, Any]) -> None:
        if self.failing:
            raise RuntimeError("waitlist hook failed")
        self.freed.append(appointment)
