"""Helpers to read PostgreSQL error details through SQLAlchemy's asyncpg adapter."""

from sqlalchemy.exc import DBAPIError


def _driver_error(error: DBAPIError) -> object:
    orig = error.orig
    return getattr(orig, "__cause__", None) or orig


def sqlstate(error: DBAPIError) -> str | None:
    code = getattr(error.orig, "sqlstate", None) or getattr(_driver_error(error), "sqlstate", None)
    return str(code) if code else None


def constraint_name(error: DBAPIError) -> str | None:
    name = getattr(_driver_error(error), "constraint_name", None)
    return str(name) if name else None


UNIQUE_VIOLATION = "23505"
EXCLUSION_VIOLATION = "23P01"
CHECK_VIOLATION = "23514"
