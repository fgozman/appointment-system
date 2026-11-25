from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

ALEMBIC_INI = Path("alembic.ini")


def expected_heads(alembic_ini: Path = ALEMBIC_INI) -> frozenset[str]:
    """Head revisions of the migration scripts shipped with this build."""
    return frozenset(ScriptDirectory.from_config(Config(str(alembic_ini))).get_heads())


async def applied_revisions(conn: AsyncConnection) -> frozenset[str]:
    if not await conn.scalar(text("SELECT to_regclass('alembic_version') IS NOT NULL")):
        return frozenset()
    rows = await conn.execute(text("SELECT version_num FROM alembic_version"))
    return frozenset(rows.scalars())
