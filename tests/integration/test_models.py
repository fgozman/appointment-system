"""P1: SQLAlchemy models describe exactly the schema the migrations create."""

from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Base


def _diff(sync_conn: Connection) -> list[Any]:
    context = MigrationContext.configure(
        sync_conn,
        opts={"compare_type": True, "include_name": _skip_alembic_version},
    )
    return list(compare_metadata(context, Base.metadata))


def _skip_alembic_version(name: str | None, type_: str, _parents: Any) -> bool:
    return not (type_ == "table" and name == "alembic_version")


async def test_P1_models_match_migrated_schema(db_connection: AsyncConnection) -> None:
    assert await db_connection.run_sync(_diff) == []


def test_P1_every_table_has_a_model() -> None:
    assert len(Base.metadata.tables) == 31
