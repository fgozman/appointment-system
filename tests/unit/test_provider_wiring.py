"""Configured providers replace the unconfigured adapters (DEPLOYMENT.md 6.1)."""

import httpx

from appointments.adapters.brevo import BrevoEmail
from appointments.adapters.providers import build_email, build_messaging
from appointments.adapters.system_clock import SystemClock
from appointments.adapters.twilio import TwilioMessaging
from appointments.adapters.unconfigured import UnconfiguredEmail, UnconfiguredMessaging
from appointments.config import Settings

DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


def test_P5_unconfigured_until_every_variable_is_set() -> None:
    http = httpx.AsyncClient()
    partial = Settings(database_url=DB, twilio_account_sid="AC1", brevo_api_key="k")
    assert isinstance(build_messaging(partial, http, SystemClock()), UnconfiguredMessaging)
    assert isinstance(build_email(partial, http), UnconfiguredEmail)
    full = Settings(
        database_url=DB,
        twilio_account_sid="AC1",
        twilio_auth_token="t",
        twilio_whatsapp_from="+40700000001",
        twilio_sms_from="+40700000002",
        brevo_api_key="k",
        email_from="noreply@example.eu",
    )
    assert isinstance(build_messaging(full, http, SystemClock()), TwilioMessaging)
    assert isinstance(build_email(full, http), BrevoEmail)


async def test_T_P7_02_the_api_and_the_worker_offer_freed_slots_to_the_waitlist() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from appointments.container import AppOverrides, build_services
    from appointments.services.waitlist import Waitlist
    from appointments.worker import process

    settings = Settings(database_url=DB)
    engine = create_async_engine(DB)
    async with httpx.AsyncClient() as http:
        services = build_services(settings, engine, http, AppOverrides())
    built = process.build(settings)
    try:
        assert isinstance(services.waitlist, Waitlist)
        assert isinstance(built.worker.deps.waitlist, Waitlist)
    finally:
        await built.aclose()
        await engine.dispose()


async def test_T_P8_01_the_api_builds_models_from_the_registry() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from appointments.adapters.chat_models import RegistryChatModelFactory
    from appointments.container import AppOverrides, build_services
    from appointments.observability.model_metrics import MeteredModels

    engine = create_async_engine(DB)
    try:
        async with httpx.AsyncClient() as http:
            services = build_services(Settings(database_url=DB), engine, http, AppOverrides())
        assert isinstance(services.chat_models, MeteredModels)  # counted per node (Phase 9)
        assert isinstance(services.chat_models.inner, RegistryChatModelFactory)
    finally:
        await engine.dispose()


def test_T_P8_16_the_api_checkpoints_in_postgres() -> None:
    from fastapi.testclient import TestClient
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from appointments.main import create_app

    app = create_app(Settings(database_url=DB))
    with TestClient(app):
        assert isinstance(app.state.services.conversations.checkpointer, AsyncPostgresSaver)
