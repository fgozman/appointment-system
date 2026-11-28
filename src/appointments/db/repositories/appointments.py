from typing import Any

from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.errors import UNIQUE_VIOLATION, constraint_name, sqlstate
from appointments.db.models import Appointment
from appointments.domain.reference_codes import generate_reference_code
from appointments.ports.random import RandomSource

REFERENCE_CODE_CONSTRAINT = "appointments_reference_code_unique"


class ReferenceCodesExhaustedError(RuntimeError):
    """Every generated reference code collided; practically impossible at 32^6 codes."""


async def insert_appointment(
    conn: AsyncConnection, values: dict[str, Any], random: RandomSource, max_code_attempts: int = 5
) -> dict[str, Any]:
    """Insert with a fresh reference code, regenerating it on collision: one savepoint per
    code; any other integrity error (e.g. `exclusion_violation`) propagates with the
    transaction usable."""
    for _ in range(max_code_attempts):
        row = values | {"reference_code": generate_reference_code(random)}
        try:
            async with conn.begin_nested():
                result = await conn.execute(
                    insert(Appointment).values(**row).returning(Appointment)
                )
                return dict(result.mappings().one())
        except IntegrityError as error:
            if not _is_reference_collision(error):
                raise
    raise ReferenceCodesExhaustedError


def _is_reference_collision(error: IntegrityError) -> bool:
    return sqlstate(error) == UNIQUE_VIOLATION and constraint_name(error) == (
        REFERENCE_CODE_CONSTRAINT
    )
