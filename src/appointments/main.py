from fastapi import FastAPI

from appointments.api import health
from appointments.api.errors import PROBLEM_RESPONSES, install_error_handlers
from appointments.api.openapi import install_openapi
from appointments.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()  # read from the environment
    app = FastAPI(title="Appointment System API", version="1.0.0", responses=PROBLEM_RESPONSES)
    app.state.settings = settings
    install_error_handlers(app)
    install_openapi(app)
    app.include_router(health.router)
    return app
