"""Small helpers for tenant-table CRUD. Row-level security scopes every statement to the
principal's company; database constraints are translated into SPEC 10.3 problems."""

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import ColumnElement, Table, delete, insert, select, tuple_, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.orm import DeclarativeBase

from appointments.db.errors import CHECK_VIOLATION, constraint_name, sqlstate
from appointments.errors import AppError, not_found

FOREIGN_KEY_VIOLATION = "23503"
Constraints = Mapping[str, AppError]
_NONE: Constraints = {}


def _table(model: type[DeclarativeBase]) -> Table:
    table = model.__table__
    if not isinstance(table, Table):  # declarative models always map a Table
        raise TypeError(f"{model.__name__} does not map a Table")
    return table


@asynccontextmanager
async def translated(
    conn: AsyncConnection, constraints: Constraints = _NONE
) -> AsyncIterator[None]:
    """Run inside a savepoint; named constraints map to their problem, unknown references
    and check violations to 422 `invalid_request`."""
    try:
        async with conn.begin_nested():
            yield
    except DBAPIError as error:
        name, state = constraint_name(error), sqlstate(error)
        if name is not None and name in constraints:
            raise constraints[name] from None
        if state == FOREIGN_KEY_VIOLATION:
            raise AppError(422, "invalid_request", "a referenced record does not exist") from None
        if state == CHECK_VIOLATION:
            raise AppError(422, "invalid_request", "the values violate a rule") from None
        raise


async def get(
    conn: AsyncConnection, model: type[DeclarativeBase], row_id: uuid.UUID
) -> dict[str, Any]:
    table = _table(model)
    found = (await conn.execute(select(table).where(table.c.id == row_id))).mappings().one_or_none()
    if found is None:
        raise not_found()
    return dict(found)


async def page(
    conn: AsyncConnection,
    model: type[DeclarativeBase],
    order: Sequence[str],
    limit: int,
    after: tuple[Any, ...] | None,
    *filters: ColumnElement[bool],
) -> list[dict[str, Any]]:
    table = _table(model)
    columns = [table.c[name] for name in order]
    query = select(table).where(*filters).order_by(*columns).limit(limit)
    if after is not None:
        query = query.where(tuple_(*columns) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def create(
    conn: AsyncConnection,
    model: type[DeclarativeBase],
    values: Mapping[str, Any],
    constraints: Constraints = _NONE,
) -> dict[str, Any]:
    table = _table(model)
    async with translated(conn, constraints):
        row = (await conn.execute(insert(table).values(**values).returning(table))).mappings().one()
    return dict(row)


async def change(
    conn: AsyncConnection,
    model: type[DeclarativeBase],
    row_id: uuid.UUID,
    values: Mapping[str, Any],
    constraints: Constraints = _NONE,
) -> dict[str, Any]:
    table = _table(model)
    async with translated(conn, constraints):
        result = await conn.execute(
            update(table).where(table.c.id == row_id).values(**values).returning(table)
        )
        row = result.mappings().one_or_none()
    if row is None:
        raise not_found()
    return dict(row)


async def remove(
    conn: AsyncConnection,
    model: type[DeclarativeBase],
    row_id: uuid.UUID,
    constraints: Constraints = _NONE,
) -> None:
    table = _table(model)
    async with translated(conn, constraints):
        result = await conn.execute(delete(table).where(table.c.id == row_id).returning(table.c.id))
        deleted = result.first()
    if deleted is None:
        raise not_found()
