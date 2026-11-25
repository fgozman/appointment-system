"""RFC 9457 problem+json responses with a `code` from SPEC.md 10.3."""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

from appointments.auth.errors import AccessDenied, AuthenticationFailed

PROBLEM_JSON = "application/problem+json"


class Problem(BaseModel):
    """RFC 9457 problem details; `code` is one of SPEC.md 10.3."""

    model_config = ConfigDict(extra="allow")

    type: str
    title: str
    status: int
    code: str | None = None
    detail: str | None = None
    instance: str | None = None


PROBLEM_RESPONSES: dict[int | str, dict[str, Any]] = {
    "default": {
        "description": "Problem details (RFC 9457)",
        "content": {PROBLEM_JSON: {"schema": {"$ref": "#/components/schemas/Problem"}}},
    }
}

_CODE_BY_STATUS = {
    400: "invalid_request",
    401: "unauthorized",
    403: "insufficient_scope",
    404: "not_found",
    405: "invalid_request",
    412: "version_mismatch",
    422: "invalid_request",
    429: "rate_limited",
    500: "internal_error",
}


def problem_response(
    request: Request,
    status: int,
    code: str | None,
    detail: str | None = None,
    extra: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "instance": request.url.path,
    }
    if code is not None:
        body["code"] = code
    if detail:
        body["detail"] = detail
    body.update(extra or {})
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)


async def _http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    detail: str | None = exc.detail
    if detail == HTTPStatus(exc.status_code).phrase:
        detail = None
    return problem_response(
        request,
        exc.status_code,
        _CODE_BY_STATUS.get(exc.status_code),
        detail,
        headers=dict(exc.headers) if exc.headers else None,
    )


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"loc": list(err.get("loc", ())), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return problem_response(
        request, 422, "invalid_request", "Request validation failed", {"errors": errors}
    )


class ApiError(Exception):
    """A business error answered as problem+json with a SPEC 10.3 code."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str | None = None,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra
        self.headers = headers


async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
    return problem_response(request, exc.status, exc.code, exc.detail, exc.extra, exc.headers)


async def _authentication_failed(request: Request, exc: AuthenticationFailed) -> JSONResponse:
    presented = "authorization" in request.headers
    challenge = 'Bearer error="invalid_token"' if presented else "Bearer"
    return problem_response(request, 401, exc.code, headers={"WWW-Authenticate": challenge})


async def _access_denied(request: Request, exc: AccessDenied) -> JSONResponse:
    return problem_response(request, 403, exc.code)


def internal_error_response(request: Request) -> JSONResponse:
    """500 problem without internals; the request middleware logs the cause."""
    return problem_response(request, 500, "internal_error")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _http_exception)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(ApiError, _api_error)  # type: ignore[arg-type]
    app.add_exception_handler(AuthenticationFailed, _authentication_failed)  # type: ignore[arg-type]
    app.add_exception_handler(AccessDenied, _access_denied)  # type: ignore[arg-type]
