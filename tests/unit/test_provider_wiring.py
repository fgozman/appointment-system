"""Configured providers replace the unconfigured adapters (DEPLOYMENT.md 6.1)."""

import base64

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


async def test_T_D_19_the_api_factory_blocks_the_direct_anthropic_api_in_production() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from appointments.adapters.chat_models import RegistryChatModelFactory
    from appointments.container import AppOverrides, build_services
    from appointments.observability.model_metrics import MeteredModels

    production = Settings(
        app_env="production",
        database_url=DB,
        platform_database_url=DB,
        oidc_platform_issuer="https://auth.example.eu/realms/platform",
        oidc_customers_issuer="https://auth.example.eu/realms/customers",
        keycloak_admin_client_secret="s",
        webhook_secret_encryption_key=base64.b64encode(bytes(range(32))).decode(),  # test-only
        public_base_url="https://api.example.eu",
    )
    engine = create_async_engine(DB)
    try:
        async with httpx.AsyncClient() as http:
            services = build_services(production, engine, http, AppOverrides())
        assert isinstance(services.chat_models, MeteredModels)
        assert isinstance(services.chat_models.inner, RegistryChatModelFactory)
        assert services.chat_models.inner.blocked_providers == frozenset({"anthropic"})
        assert services.blocked_model_providers == frozenset({"anthropic"})
    finally:
        await engine.dispose()


async def test_P10_the_api_decrypts_with_the_previous_key_during_rotation() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from appointments.container import AppOverrides, build_services
    from appointments.crypto import SecretBox

    old = base64.b64encode(bytes(range(32))).decode()  # test-only keys
    new = base64.b64encode(bytes(range(32, 64))).decode()
    settings = Settings(
        database_url=DB,
        webhook_secret_encryption_key=new,
        webhook_secret_encryption_key_previous=old,
    )
    engine = create_async_engine(DB)
    try:
        async with httpx.AsyncClient() as http:
            services = build_services(settings, engine, http, AppOverrides())
        assert services.secret_box is not None
        sealed = SecretBox.from_base64(old).encrypt("whsec_x")
        assert services.secret_box.decrypt(sealed) == "whsec_x"
    finally:
        await engine.dispose()
