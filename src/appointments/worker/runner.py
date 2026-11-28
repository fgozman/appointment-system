"""The worker process (`appointments worker`): runs every job until nothing is due, then
sleeps `WORKER_POLL_SECONDS`. Connects as `app_jobs` (BYPASSRLS)."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.observability.metrics import DUE_LAG
from appointments.worker.jobs import JOBS, Job, WorkerDeps

log = logging.getLogger(__name__)

# Oldest due row not yet handled, per alerting job (`JobLag`, DEPLOYMENT.md 13.2).
_OLDEST_DUE = {
    "reminders": "SELECT min(send_at) FROM reminders WHERE status = 'pending' AND send_at <= :now",
    "waitlist_offers": (
        "SELECT min(coalesce(send_after, created_at)) FROM notifications "
        "WHERE template_key = 'waitlist_offer' AND status = 'queued' "
        "AND coalesce(send_after, created_at) <= :now"
    ),
}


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
        self.totals: dict[str, int] = {}  # rows handled per job since start (/metrics)
        self.failures: dict[str, int] = {}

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
                    self.record_failure(name)
                    break
                counts[name] += 1
            self.record(name, counts[name])
        try:
            await self.measure_lag()
        except Exception:
            log.exception("lag measurement failed")
        return counts

    async def measure_lag(self) -> dict[str, float]:
        """Seconds since the oldest still-due reminder and waitlist offer were due."""
        now = self._deps.clock.now()
        lag: dict[str, float] = {}
        async with self._database.jobs() as conn:
            for queue, query in _OLDEST_DUE.items():
                oldest = await conn.scalar(text(query), {"now": now})
                lag[queue] = 0.0 if oldest is None else (now - oldest).total_seconds()
                DUE_LAG.set(lag[queue], queue=queue)
        return lag

    def record(self, job: str, rows: int) -> None:
        self.totals[job] = self.totals.get(job, 0) + rows

    def record_failure(self, job: str) -> None:
        self.failures[job] = self.failures.get(job, 0) + 1

    async def run_forever(self, poll_seconds: float, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.run_once()
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
