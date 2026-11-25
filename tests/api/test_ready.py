from appointments.config import Settings
from appointments.lifecycle import DrainState
from appointments.main import create_app
from tests.api.asgi import running
from tests.api.conftest import UNREACHABLE_DB
from tests.db import run_alembic, scratch_database


async def test_T_P0_01_ready_200_when_database_at_head(database_url: str) -> None:
    async with running(create_app(Settings(database_url=database_url))) as client:
        response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_T_P0_01_T_D_05_ready_503_when_database_unreachable() -> None:
    async with running(create_app(Settings(database_url=UNREACHABLE_DB))) as client:
        ready = await client.get("/ready")
        health = await client.get("/health")
    assert ready.status_code == 503
    assert ready.json() == {"status": "not_ready", "reason": "database_unreachable"}
    assert health.status_code == 200


async def test_T_P0_01_T_D_05_ready_503_when_migrations_behind(postgres_url: str) -> None:
    async with (
        scratch_database(postgres_url) as url,
        running(create_app(Settings(database_url=url))) as client,
    ):
        never_migrated = await client.get("/ready")
        await run_alembic(url, "upgrade", "head")
        at_head = await client.get("/ready")
        await run_alembic(url, "downgrade", "-1")
        one_behind = await client.get("/ready")
    assert never_migrated.status_code == 503
    assert never_migrated.json() == {"status": "not_ready", "reason": "migrations_behind"}
    assert at_head.status_code == 200
    assert one_behind.status_code == 503
    assert one_behind.json()["reason"] == "migrations_behind"


async def test_T_D_05_ready_503_while_draining(database_url: str) -> None:
    drain = DrainState()
    app = create_app(Settings(database_url=database_url), drain=drain)
    async with running(app) as client:
        before = await client.get("/ready")
        drain.start()
        during = await client.get("/ready")
        health = await client.get("/health")
    assert before.status_code == 200
    assert during.status_code == 503
    assert during.json() == {"status": "not_ready", "reason": "draining"}
    assert health.status_code == 200


def test_drain_state_starts_once() -> None:
    drain = DrainState()
    assert not drain.draining
    drain.start()
    drain.start()
    assert drain.draining
