import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from appointments.db.errors import UNIQUE_VIOLATION, constraint_name, sqlstate
from appointments.db.models import Appointment
from appointments.domain.reference_codes import generate_reference_code
from appointments.ports.random import RandomSource

REFERENCE_CODE_CONSTRAINT = "appointments_reference_code_unique"


class ReferenceCodesExhaustedError(RuntimeError):
    """Every generated reference code collided; practically impossible at 32^6 codes."""


class AppointmentRepository:
    def __init__(
        self, session: AsyncSession, random: RandomSource, max_code_attempts: int = 5
    ) -> None:
        self._session = session
        self._random = random
        self._max_code_attempts = max_code_attempts

    async def add(self, appointment: Appointment) -> Appointment:
        """Insert with a fresh reference code, regenerating it on collision (savepoint per try)."""
        for _ in range(self._max_code_attempts):
            appointment.reference_code = generate_reference_code(self._random)
            try:
                async with self._session.begin_nested():
                    self._session.add(appointment)
            except IntegrityError as error:
                if not _is_reference_collision(error):
                    raise
                continue
            return appointment
        raise ReferenceCodesExhaustedError

    async def expire_holds(self, resource_id: uuid.UUID | None, now: datetime) -> int:
        """Release holds due at `now` (all visible resources when `resource_id` is None)."""
        released = await self._session.scalar(select(func.expire_holds(resource_id, now)))
        return int(released or 0)


def _is_reference_collision(error: IntegrityError) -> bool:
    return sqlstate(error) == UNIQUE_VIOLATION and constraint_name(error) == (
        REFERENCE_CODE_CONSTRAINT
    )
