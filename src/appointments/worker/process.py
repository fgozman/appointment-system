"""`appointments worker`: builds the worker from settings (`DATABASE_URL` is the `app_jobs`
connection) and runs it until SIGTERM or SIGINT."""

import asyncio
import signal

from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.adapters.system_clock import SystemClock
from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.config import Settings
from appointments.db.session import create_engine
from appointments.observability.logging import configure_logging
from appointments.ports.waitlist import NoWaitlist
from appointments.services.notices import Notices
from appointments.worker.jobs import WorkerDeps
from appointments.worker.runner import EngineJobsDatabase, Worker


def build(settings: Settings) -> tuple[Worker, AsyncEngine]:
    """Connects lazily; the Twilio and Brevo adapters replace the unconfigured ones once
    configured (Phase 5, session 2)."""
    engine = create_engine(settings.database_url)
    deps = WorkerDeps(
        clock=SystemClock(),
        messaging=UnconfiguredMessaging(),
        email=UnconfiguredEmail(),
        notices=Notices(settings.public_base_url),
        waitlist=NoWaitlist(),
    )
    return Worker(EngineJobsDatabase(engine), deps), engine


async def run(settings: Settings, once: bool) -> None:
    configure_logging(settings.log_level)
    worker, engine = build(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    try:
        if once:
            await worker.run_once()
        else:
            await worker.run_forever(settings.worker_poll_seconds, stop)
    finally:
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(signum)
        await engine.dispose()
