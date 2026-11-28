"""`appointments worker`: builds the worker from settings (`DATABASE_URL` is the `app_jobs`
connection) and runs it until SIGTERM or SIGINT."""

import asyncio
import signal
from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.adapters.http_webhooks import HttpWebhookSender, public_client
from appointments.adapters.providers import build_email, build_messaging
from appointments.adapters.system_clock import SystemClock
from appointments.adapters.system_random import SystemRandomSource
from appointments.config import Settings
from appointments.crypto import SecretBox
from appointments.db.session import create_engine
from appointments.observability.logging import configure_logging
from appointments.services.notices import Notices
from appointments.services.waitlist import Waitlist
from appointments.worker.jobs import WorkerDeps
from appointments.worker.metrics import MetricsServer
from appointments.worker.runner import EngineJobsDatabase, Worker


@dataclass
class Built:
    worker: Worker
    engine: AsyncEngine
    http: httpx.AsyncClient
    webhook_http: httpx.AsyncClient  # public addresses only (SSRF)

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.webhook_http.aclose()
        await self.engine.dispose()


def build(settings: Settings) -> Built:
    """Connects lazily. Without `WEBHOOK_SECRET_ENCRYPTION_KEY` webhook deliveries wait."""
    engine = create_engine(settings.database_url)
    http = httpx.AsyncClient()
    webhook_http = public_client()
    clock = SystemClock()
    key = settings.webhook_secret_encryption_key
    notices = Notices(settings.public_base_url)
    deps = WorkerDeps(
        clock=clock,
        messaging=build_messaging(settings, http, clock),
        email=build_email(settings, http),
        notices=notices,
        waitlist=Waitlist(clock, SystemRandomSource(), notices),
        webhooks=HttpWebhookSender(webhook_http),
        secret_box=(
            SecretBox.from_base64(key, previous=settings.webhook_secret_encryption_key_previous)
            if key
            else None
        ),
    )
    return Built(Worker(EngineJobsDatabase(engine), deps), engine, http, webhook_http)


async def run(settings: Settings, once: bool) -> None:
    configure_logging(settings.log_level)
    built = build(settings)
    worker = built.worker
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    metrics = MetricsServer(worker, port=settings.worker_metrics_port)
    if settings.worker_metrics_port and not once:
        await metrics.start()
    try:
        if once:
            await worker.run_once()
        else:
            await worker.run_forever(settings.worker_poll_seconds, stop)
    finally:
        await metrics.stop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(signum)
        await built.aclose()
