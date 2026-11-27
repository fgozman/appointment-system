"""The worker process (`appointments worker`): runs every job until nothing is due, then
sleeps `WORKER_POLL_SECONDS`. Connects as `app_jobs` (BYPASSRLS)."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.worker.jobs import JOBS, Job, WorkerDeps

log = logging.getLogger(__name__)


class JobsDatabase(Protocol):
    def jobs(self) -> AbstractAsyncContextManager[AsyncConnection]:
        """A transaction as `app_jobs`; the job sets the tenant context per row."""
        ...


class EngineJobsDatabase:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def jobs(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            yield conn


class Worker:
    def __init__(
        self,
        database: JobsDatabase,
        deps: WorkerDeps,
        jobs: Sequence[tuple[str, Job]] = JOBS,
        batch: int = 500,
    ) -> None:
        self._database = database
        self._deps = deps
        self._jobs = jobs
        self._batch = batch

    @property
    def deps(self) -> WorkerDeps:
        return self._deps

    async def run_once(self) -> dict[str, int]:
        """Rows handled per job. A failing row is rolled back and retried next pass."""
        counts = {}
        for name, job in self._jobs:
            counts[name] = 0
            for _ in range(self._batch):
                try:
                    async with self._database.jobs() as conn:
                        if not await job(conn, self._deps):
                            break
                except Exception:
                    log.exception("job failed", extra={"job": name})
                    break
                counts[name] += 1
        return counts

    async def run_forever(self, poll_seconds: float, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.run_once()
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
