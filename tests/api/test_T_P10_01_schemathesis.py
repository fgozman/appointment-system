"""T-P10-01: a Schemathesis run against the app finds no 5xx, and every response matches
the OpenAPI document.

Schemathesis generates the requests of every operation from the generated document;
they go through the in-process app (as in every API test: the test's rolled-back
connection, `app_api` with row-level security, fakes for providers), signed in as a
company admin (all company scopes) or, for `/v1/platform/*`, a platform admin.
Hypothesis is derandomized, so the run is the same every time (AGENTS.md: no randomness).
"""

from typing import Any

import httpx
import pytest
import schemathesis
from hypothesis import HealthCheck, Phase, given, settings
from schemathesis.checks import not_a_server_error
from schemathesis.core.result import Err
from schemathesis.schemas import APIOperation
from schemathesis.specs.openapi.checks import (
    content_type_conformance,
    response_schema_conformance,
    status_code_conformance,
)

from appointments.config import Settings
from appointments.main import create_app
from tests.api.conftest import UNREACHABLE_DB, ApiTenant

SCHEMA = schemathesis.openapi.from_dict(create_app(Settings(database_url=UNREACHABLE_DB)).openapi())


def _operations() -> dict[str, APIOperation[Any, Any, Any, Any]]:
    operations = {}
    for result in SCHEMA.get_all_operations():
        if isinstance(result, Err):  # the generated document must load completely
            raise result.err()
        operations[result.ok().label] = result.ok()
    return operations


OPERATIONS = _operations()
CHECKS = [
    not_a_server_error,
    status_code_conformance,
    content_type_conformance,
    response_schema_conformance,
]
# `/ready` is a probe, not an API error: 503 while the database is unreachable is its
# documented answer (DEPLOYMENT.md 10); its body and status are still checked.
PROBES = {"GET /ready"}
EXAMPLES_PER_OPERATION = 25
_BODY_KEYS = ("params", "json", "content", "data", "files")

pytestmark = pytest.mark.slow


def _request(kwargs: dict[str, Any], authorization: str) -> dict[str, Any]:
    headers = {k: v for k, v in kwargs["headers"].items() if k.lower() != "authorization"}
    request = {"method": kwargs["method"], "url": kwargs["url"], "headers": headers}
    request["headers"]["Authorization"] = authorization
    if kwargs.get("cookies"):
        request["cookies"] = kwargs["cookies"]
    return request | {key: kwargs[key] for key in _BODY_KEYS if kwargs.get(key) is not None}


def test_T_P10_01_every_operation_is_exercised() -> None:
    assert len(OPERATIONS) >= 100
    assert "POST /v1/appointments" in OPERATIONS


@pytest.mark.parametrize("label", sorted(OPERATIONS))
async def test_T_P10_01_no_server_errors_and_responses_match_the_schema(
    label: str, api: httpx.AsyncClient, tenant_a: ApiTenant, platform_headers: dict[str, str]
) -> None:
    operation = OPERATIONS[label]
    authorization = (
        platform_headers["Authorization"]
        if operation.path.startswith("/v1/platform")
        else tenant_a.headers()["Authorization"]
    )
    failures: list[str] = []

    for case in _cases(operation):
        kwargs = case.as_transport_kwargs(base_url=str(api.base_url).rstrip("/"))
        request = _request(kwargs, authorization)
        api.cookies.clear()
        api.cookies.update(request.pop("cookies", {}))
        response = await api.request(**request)
        try:
            checks = [c for c in CHECKS if c is not not_a_server_error or label not in PROBES]
            case.validate_response(response, checks=checks)
        except Exception as failure:
            failures.append(
                f"{request['method']} {request['url']} → {response.status_code}: {failure}"
            )
    assert not failures, "\n\n".join(failures[:5])


def _cases(operation: Any) -> list[Any]:
    """Draw the operation's cases up front: Hypothesis cannot run a nested async test."""
    cases: list[Any] = []

    @settings(
        max_examples=EXAMPLES_PER_OPERATION,
        derandomize=True,
        deadline=None,
        database=None,
        phases=[Phase.explicit, Phase.generate],
        suppress_health_check=list(HealthCheck),
    )
    @given(case=operation.as_strategy())
    def draw(case: Any) -> None:
        cases.append(case)

    draw()
    return cases
