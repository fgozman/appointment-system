"""LangGraph's Postgres checkpointer (SPEC 12.1) on a psycopg pool.

Its tables live in the `langgraph` schema (migration 0013); the pool's connections use that
search path and, like the rest of the API, connect with `DATABASE_URL` (`app_api`).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import make_url

POOL_SIZE = 5


def checkpoint_conninfo(database_url: str) -> str:
    """`postgresql+asyncpg://…?ssl=x` (SQLAlchemy) → `postgresql://…?sslmode=x` (libpq)."""
    url = make_url(database_url).set(drivername="postgresql")
    query = dict(url.query)
    if "ssl" in query:
        query["sslmode"] = query.pop("ssl")
    return url.set(query=query).render_as_string(hide_password=False)


@asynccontextmanager
async def postgres_checkpointer(
    database_url: str, role: str | None = None
) -> AsyncIterator[AsyncPostgresSaver]:
    """`role` switches the connections to that role (tests connect as the owner)."""
    options = "-c search_path=langgraph" + (f" -c role={role}" if role else "")
    kwargs: dict[str, Any] = {
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
        "options": options,
    }
    pool: AsyncConnectionPool[AsyncConnection[Any]] = AsyncConnectionPool(
        checkpoint_conninfo(database_url),
        min_size=0,  # connect on first use: startup never waits for the database
        max_size=POOL_SIZE,
        kwargs=kwargs,
        open=False,
    )
    await pool.open(wait=False)
    try:
        yield AsyncPostgresSaver(pool)
    finally:
        await pool.close()
