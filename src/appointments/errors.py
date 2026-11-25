"""Errors raised by services and answered by the API as problem+json (SPEC 10.3 codes)."""

from typing import Any


class AppError(Exception):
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


class CommittedRejection(AppError):
    """A rejection whose writes so far must be committed before answering (a wrong code
    counts an attempt; a late cancel creates an inbox item)."""


def not_found() -> AppError:
    return AppError(404, "not_found")


def already_exists(detail: str) -> AppError:
    return AppError(409, "already_exists", detail)


def in_use(detail: str) -> AppError:
    return AppError(409, "in_use", detail)
