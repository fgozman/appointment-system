from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
from fastapi import FastAPI

from appointments.adapters.checkpointer import postgres_checkpointer
from appointments.api import (
    api_keys,
    appointments,
    availability,
    client_verifications,
    clients,
    company,
    faq,
    gdpr,
    health,
    holds,
    inbound,
    inbox,
    locations,
    me,
    message_templates,
    model_registry,
    platform,
    resources,
    schedules,
    security_events,
    service_categories,
    services,
    sessions,
    staff_appointments,
    stay_rules,
    users,
    waitlist,
    webhooks,
)
from appointments.api.errors import PROBLEM_RESPONSES, install_error_handlers
from appointments.api.middleware import RequestContextMiddleware, SecurityHeadersMiddleware
from appointments.api.openapi import install_openapi
from appointments.config import Settings
from appointments.container import AppOverrides, build_services
from appointments.db.migrations import expected_heads
from appointments.db.session import create_engine
from appointments.lifecycle import PROCESS_DRAIN, DrainState, install_sigterm_drain
from appointments.observability.logging import configure_logging
from appointments.observability.tracing import build_tracer_provider


def create_app(
    settings: Settings | None = None,
    drain: DrainState | None = None,
    overrides: AppOverrides | None = None,
) -> FastAPI:
    settings = settings or Settings()  # read from the environment
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The engine belongs to the serving event loop; it connects lazily.
        app.state.engine = create_engine(settings.database_url)
        platform_engine = (
            create_engine(settings.platform_database_url)
            if settings.platform_database_url
            else None
        )
        http = httpx.AsyncClient()
        given = overrides or AppOverrides()
        checkpoints = AsyncExitStack()
        if given.checkpointer is None:
            saver = await checkpoints.enter_async_context(
                postgres_checkpointer(settings.database_url)
            )
            given = replace(given, checkpointer=saver)
        tracer_provider = None
        if given.tracer_provider is None:
            tracer_provider = build_tracer_provider(settings, "appointments-api")
            given = replace(given, tracer_provider=tracer_provider)
        app.state.services = build_services(
            settings, app.state.engine, http, given, platform_engine
        )
        restore_sigterm = install_sigterm_drain(app.state.drain, settings.shutdown_drain_seconds)
        try:
            yield
        finally:
            restore_sigterm()
            if tracer_provider is not None:
                tracer_provider.shutdown()  # flushes pending spans
            await checkpoints.aclose()
            await http.aclose()
            if platform_engine is not None:
                await platform_engine.dispose()
            await app.state.engine.dispose()

    app = FastAPI(
        title="Appointment System API",
        version="1.0.0",
        responses=PROBLEM_RESPONSES,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.drain = drain or PROCESS_DRAIN
    app.state.expected_heads = expected_heads()
    install_error_handlers(app)
    install_openapi(app)
    app.add_middleware(RequestContextMiddleware)
    # Added last, so outermost: the 500 problem written for a crash gets the headers too.
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(health.router)
    for module in (
        me,
        platform,
        security_events,
        users,
        api_keys,
        company,
        service_categories,
        services,
        resources,
        locations,
        schedules,
        stay_rules,
        faq,
        message_templates,
        webhooks,
        model_registry,
        availability,
        holds,
        appointments,
        waitlist,
        sessions,
        staff_appointments,
        clients,
        gdpr,
        inbox,
        client_verifications,
        inbound,
    ):
        app.include_router(module.router)
    return app


def __getattr__(name: str) -> Any:
    """`appointments.main:app` for `uvicorn --reload`; built on first access."""
    if name == "app":
        return create_app()
    raise AttributeError(name)
