import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from appointments.api.errors import internal_error_response
from appointments.observability import metrics
from appointments.observability.context import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

logger = logging.getLogger("appointments.request")


class RequestContextMiddleware:
    """Assigns a request id, writes the access log and turns crashes into 500 problems.

    Runs as plain ASGI so the request id context variable reaches every handler.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        request_id = _request_id(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            logger.error("unhandled error", exc_info=exc)
            if response_started:
                raise
            await internal_error_response(request)(scope, receive, send_with_request_id)
        finally:
            elapsed = time.perf_counter() - started
            logger.info(
                "request completed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": status,
                    "duration_ms": round(elapsed * 1000, 1),
                },
            )
            _record(request.method, _route(scope), status, elapsed)
            request_id_var.reset(token)


_CREDENTIAL_HEADERS = (b"authorization", b"x-client-token")


class SecurityHeadersMiddleware:
    """Security headers of DEPLOYMENT.md 10 (T-D-09).

    Every response: HSTS, `nosniff`, `no-referrer`. JSON (and problem+json) responses:
    `Content-Security-Policy: default-src 'none'` (the HTML of `/docs` needs scripts).
    A request carrying a credential (`Authorization`, `X-Client-Token`), accepted or not,
    gets `Cache-Control: no-store`.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        authenticated = any(name in _CREDENTIAL_HEADERS for name, _ in scope["headers"])

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                if "json" in headers.get("content-type", ""):
                    headers["Content-Security-Policy"] = "default-src 'none'"
                if authenticated:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _route(scope: Scope) -> str:
    """The matched route template (`/v1/appointments/{appointment_id}`), never the raw path."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


def _record(method: str, route: str, status: int, seconds: float) -> None:
    metrics.HTTP_REQUESTS.inc(method=method, route=route, status=str(status))
    metrics.HTTP_DURATION.observe(seconds, method=method, route=route)


def _request_id(incoming: str | None) -> str:
    if incoming and _VALID_REQUEST_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex
