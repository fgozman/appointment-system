from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from appointments.api.errors import Problem


def install_openapi(app: FastAPI) -> None:
    """Generate OpenAPI 3.1 with the shared `Problem` schema in components."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            document = get_openapi(title=app.title, version=app.version, routes=app.routes)
            schemas = document.setdefault("components", {}).setdefault("schemas", {})
            schemas["Problem"] = Problem.model_json_schema(
                ref_template="#/components/schemas/{model}"
            )
            app.openapi_schema = document
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
