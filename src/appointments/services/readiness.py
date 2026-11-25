import asyncio
import logging
from enum import StrEnum

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.db.migrations import applied_revisions
from appointments.lifecycle import DrainState

CHECK_TIMEOUT_SECONDS = 3

logger = logging.getLogger(__name__)


class NotReady(StrEnum):
    DRAINING = "draining"
    DATABASE_UNREACHABLE = "database_unreachable"
    MIGRATIONS_BEHIND = "migrations_behind"


async def check_readiness(
    engine: AsyncEngine, expected_heads: frozenset[str], drain: DrainState
) -> NotReady | None:
    """None when ready to serve traffic, otherwise the first reason it is not."""
    if drain.draining:
        return NotReady.DRAINING
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS), engine.connect() as conn:
            applied = await applied_revisions(conn)
    except (OSError, SQLAlchemyError, TimeoutError) as exc:
        logger.warning("readiness: database unreachable", extra={"error": type(exc).__name__})
        return NotReady.DATABASE_UNREACHABLE
    if applied != expected_heads:
        return NotReady.MIGRATIONS_BEHIND
    return None
