"""Worker (Phase 5): a row whose processing fails is logged, counted and passed over, so the
rows due after it still run; it is retried after `RETRY_FAILED_ROW_AFTER`. Before this, the
oldest failing row came first on every pass and stopped the job for every company."""

import dataclasses
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from appointments.config import Settings
from appointments.worker import process
from appointments.worker.jobs import Attempt, WorkerDeps
from appointments.worker.runner import RETRY_FAILED_ROW_AFTER, Worker
from tests.fakes.clock import FakeClock

BAD, GOOD_1, GOOD_2 = (uuid.UUID(int=n) for n in (1, 2, 3))


class FakeConnection:
    async def scalar(self, *args: Any, **kwargs: Any) -> None:
        return None  # lag queries: nothing due


class FakeDatabase:
    @asynccontextmanager
    async def jobs(self) -> AsyncIterator[Any]:
        yield FakeConnection()


class Queue:
    """Due rows, oldest first; `BAD` always fails, the others are handled once."""

    def __init__(self) -> None:
        self.due = [BAD, GOOD_1, GOOD_2]
        self.handled: list[uuid.UUID] = []
        self.tried: list[uuid.UUID] = []

    async def job(self, conn: Any, deps: WorkerDeps, attempt: Attempt) -> bool:
        row = next((r for r in self.due if r not in attempt.skip), None)
        if row is None:
            return False
        attempt.claimed(row)
        self.tried.append(row)
        if row == BAD:
            raise RuntimeError("undecryptable secret")
        self.due.remove(row)
        self.handled.append(row)
        return True


@pytest.fixture
async def deps() -> AsyncIterator[WorkerDeps]:
    built = process.build(Settings(database_url="postgresql+asyncpg://x:y@127.0.0.1:1/z"))
    try:
        yield dataclasses.replace(
            built.worker.deps, clock=FakeClock(datetime(2026, 3, 2, tzinfo=UTC))
        )
    finally:
        await built.aclose()


async def test_P5_a_failing_row_does_not_block_the_rows_after_it(deps: WorkerDeps) -> None:
    queue = Queue()
    worker = Worker(FakeDatabase(), deps, jobs=[("webhooks", queue.job)])

    assert await worker.run_once() == {"webhooks": 2}
    assert queue.handled == [GOOD_1, GOOD_2]
    assert worker.failures == {"webhooks": 1}


async def test_P5_a_failing_row_is_retried_after_the_delay(deps: WorkerDeps) -> None:
    queue = Queue()
    worker = Worker(FakeDatabase(), deps, jobs=[("webhooks", queue.job)])
    await worker.run_once()

    await worker.run_once()  # next pass: still waiting
    assert queue.tried.count(BAD) == 1

    clock = deps.clock
    assert isinstance(clock, FakeClock)
    clock.advance(RETRY_FAILED_ROW_AFTER)
    await worker.run_once()
    assert queue.tried.count(BAD) == 2
    assert worker.failures == {"webhooks": 2}


async def test_P5_a_failure_before_claiming_stops_the_job_for_this_pass(
    deps: WorkerDeps,
) -> None:
    calls: list[int] = []

    async def broken(conn: Any, deps: WorkerDeps, attempt: Attempt) -> bool:
        calls.append(1)
        raise RuntimeError("database unreachable")

    worker = Worker(FakeDatabase(), deps, jobs=[("reminders", broken)])
    assert await worker.run_once() == {"reminders": 0}
    assert calls == [1]
