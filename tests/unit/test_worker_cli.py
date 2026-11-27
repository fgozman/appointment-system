"""`appointments worker` (Phase 5): the worker process runs the jobs as `app_jobs`."""

import asyncio

import pytest
from typer.testing import CliRunner

from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.cli import create_cli
from appointments.config import Settings
from appointments.worker import process
from appointments.worker.runner import EngineJobsDatabase, Worker

runner = CliRunner()
UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


def test_P5_worker_command_runs_the_worker_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    async def fake_run(settings: Settings, once: bool) -> None:
        calls.append(once)

    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DB)
    monkeypatch.setattr(process, "run", fake_run)
    assert runner.invoke(create_cli(), ["worker", "--once"]).exit_code == 0
    assert runner.invoke(create_cli(), ["worker"]).exit_code == 0
    assert calls == [True, False]


async def test_P5_build_worker_uses_settings_without_connecting() -> None:
    settings = Settings(database_url=UNREACHABLE_DB, public_base_url="https://api.example.eu")
    worker, engine = process.build(settings)
    try:
        assert isinstance(worker, Worker)
        assert isinstance(worker.deps.messaging, UnconfiguredMessaging)
        assert isinstance(worker.deps.email, UnconfiguredEmail)
        assert worker.deps.notices.public_base_url == "https://api.example.eu"
    finally:
        await engine.dispose()


async def test_P5_run_forever_stops_when_asked() -> None:
    settings = Settings(database_url=UNREACHABLE_DB, worker_poll_seconds=0.01)
    worker, engine = process.build(settings)
    stop = asyncio.Event()
    stop.set()
    try:
        await asyncio.wait_for(worker.run_forever(0.01, stop), timeout=5)
    finally:
        await engine.dispose()


async def test_P5_a_failing_job_is_logged_and_the_pass_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(conn: object, deps: object) -> bool:
        raise RuntimeError("boom")

    settings = Settings(database_url=UNREACHABLE_DB)
    worker, engine = process.build(settings)
    try:
        failing = Worker(
            EngineJobsDatabase(engine),  # unreachable: every job fails
            worker.deps,
            jobs=[("broken", broken)],
        )
        assert await failing.run_once() == {"broken": 0}
        assert any(r.getMessage() == "job failed" for r in caplog.records)
    finally:
        await engine.dispose()


async def test_P5_process_run_once_and_until_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(database_url=UNREACHABLE_DB, worker_poll_seconds=0.01)
    await process.run(settings, once=True)  # the database is unreachable: logged, not raised

    import os
    import signal

    loop = asyncio.get_running_loop()
    loop.call_later(0.05, os.kill, os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(process.run(settings, once=False), timeout=5)
