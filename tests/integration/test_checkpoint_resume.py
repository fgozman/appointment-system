"""T-P8-16: a session resumes after a restart from the Postgres checkpoint: a new graph
instance with a new checkpointer (new connection, as `app_api`) continues the same thread."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.adapters.checkpointer import checkpoint_conninfo, postgres_checkpointer
from appointments.conversation.deps import Deps
from appointments.conversation.graph import build_graph
from appointments.domain.clients import ClientContact
from appointments.services.notices import Notices
from appointments.services.sessions import Conversations, StartRequest
from tests.api.database import SharedConnectionDatabase
from tests.fakes.chat_model import FakeChatModelFactory
from tests.fakes.clock import FakeClock
from tests.fakes.language import FakeLanguageDetector
from tests.fakes.random import FakeRandomSource
from tests.fakes.waitlist import RecordingWaitlist
from tests.integration import factories

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


@asynccontextmanager
async def restarted_api(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    """A fresh checkpointer on its own connection pool, as the API role."""
    async with postgres_checkpointer(database_url, role="app_api") as saver:
        yield saver


def _conversations(conn: AsyncConnection, saver: AsyncPostgresSaver) -> Conversations:
    models = FakeChatModelFactory()
    deps = Deps(
        SharedConnectionDatabase(conn),
        FakeClock(NOW),
        FakeRandomSource(seed=3),
        Notices("https://api.example.eu"),
        RecordingWaitlist(),
        models,
        FakeLanguageDetector(),
    )
    return Conversations(build_graph(saver), deps)


async def test_T_P8_16_session_resumes_from_the_postgres_checkpoint(
    db_connection: AsyncConnection, database_url: str
) -> None:
    company_id = await factories.create_company(db_connection)
    service_id = await factories.create_service(db_connection, company_id, name="Cardiologie")
    resource_id = await factories.create_resource(db_connection, company_id)
    await factories.link_service_resource(db_connection, company_id, service_id, resource_id)
    await factories.create_schedule_block(
        db_connection, company_id, resource_id, 2, 9 * 60, 12 * 60, date(2026, 1, 1)
    )
    start = StartRequest("chat", ClientContact.create("+40721234567", None), "Ana", "en")

    async with restarted_api(database_url) as saver:
        first = await _conversations(db_connection, saver).start(company_id, start)
        session_id = first.session["id"]
        slots = await _conversations(db_connection, saver).message(
            company_id, session_id, None, f"service:{service_id}"
        )
        assert slots.state["slots"]

    async with restarted_api(database_url) as saver:  # a new process: nothing in memory
        summary = await _conversations(db_connection, saver).message(
            company_id, session_id, None, "slot:0"
        )

    assert summary.state["summary"] is not None
    assert summary.state["summary"]["service"] == "Cardiologie"
    stored = await db_connection.scalar(
        text("SELECT count(*) FROM langgraph.checkpoints WHERE thread_id = :t"),
        {"t": first.session["graph_thread_id"]},
    )
    assert stored


def test_T_P8_16_checkpoint_conninfo_from_the_sqlalchemy_url() -> None:
    url = "postgresql+asyncpg://app_api:secret@db:5432/appointments?ssl=require"
    assert (
        checkpoint_conninfo(url)
        == "postgresql://app_api:secret@db:5432/appointments?sslmode=require"
    )
    assert checkpoint_conninfo("postgresql://u@h/d") == "postgresql://u@h/d"


async def test_T_P8_16_other_roles_cannot_read_checkpoints(db_connection: AsyncConnection) -> None:
    for role in ("app_platform", "app_readonly"):
        allowed = await db_connection.scalar(
            text("SELECT has_schema_privilege(:r, 'langgraph', 'USAGE')"), {"r": role}
        )
        assert allowed is False
    for role in ("app_api", "app_jobs"):
        granted = await db_connection.scalar(
            text("SELECT has_table_privilege(:r, 'langgraph.checkpoint_writes', 'DELETE')"),
            {"r": role},
        )
        assert granted is True
