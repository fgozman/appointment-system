"""Structured JSON logs on stdout. No personal data or credentials (SPEC.md 13).

Code logs ids only; as a second line of defence the formatter masks phone numbers and email
addresses in messages, string fields and exception text (database errors quote values), and
the HTTP client's request lines (full URLs with query strings) are not logged (T-P9-02).
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from appointments.observability.context import request_id_var

REDACTED = "[redacted]"
SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-client-token",
        "api_key",
        "access_token",
        "refresh_token",
        "token",
        "password",
        "secret",
        "client_secret",
    }
)
_STANDARD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "color_message",  # uvicorn: ANSI duplicate of the message
}


# E.164 numbers as stored (also `whatsapp:+…` and URL-encoded `%2B…`) and email addresses.
_PHONE = re.compile(r"(?:\+|%2B)\d{7,15}(?!\d)", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
QUIET_LOGGERS = ("httpx", "httpcore")


def scrub(text: str) -> str:
    return _EMAIL.sub("[email]", _PHONE.sub("[phone]", text))


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: REDACTED if str(key).lower() in SENSITIVE_KEYS else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return scrub(value)
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub(record.getMessage()),
            "request_id": request_id_var.get(),
        }
        extras = {k: v for k, v in vars(record).items() if k not in _STANDARD_ATTRS}
        entry.update(redact(extras))
        if record.exc_info:
            entry["exception"] = scrub(self.formatException(record.exc_info))
        return json.dumps(entry, default=str)


_HANDLER_NAME = "appointments-json"


class StdoutHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Writes to whatever `sys.stdout` is at emit time."""

    @property
    def stream(self) -> Any:
        return sys.stdout

    @stream.setter
    def stream(self, _value: Any) -> None:
        pass


def configure_logging(level: str) -> None:
    """Route every logger (uvicorn included) through one JSON handler on stdout."""
    root = logging.getLogger()
    for handler in [h for h in root.handlers if h.get_name() == _HANDLER_NAME]:
        root.removeHandler(handler)
    handler = StdoutHandler()
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    # Our middleware writes the access log; uvicorn's would include query strings.
    logging.getLogger("uvicorn.access").disabled = True
    for name in QUIET_LOGGERS:  # request lines carry full URLs (query strings)
        logging.getLogger(name).setLevel(logging.WARNING)
