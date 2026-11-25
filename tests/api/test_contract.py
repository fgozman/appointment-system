"""T-P2-17: responses match the generated OpenAPI document."""

import httpx
import pytest

from appointments.config import Settings
from appointments.main import create_app
from tests.api.conftest import UNREACHABLE_DB, ApiTenant
from tests.api.contract import ContractViolation, OpenApiContract


@pytest.fixture(scope="module")
def contract() -> OpenApiContract:
    return OpenApiContract(create_app(Settings(database_url=UNREACHABLE_DB)).openapi())


def _headers(content_type: str = "application/json") -> httpx.Headers:
    return httpx.Headers({"content-type": content_type})


def test_T_P2_17_matching_response_passes(contract: OpenApiContract) -> None:
    contract.validate("GET", "/health", 200, _headers(), b'{"status":"ok"}')


def test_T_P2_17_schema_mismatch_is_reported(contract: OpenApiContract) -> None:
    with pytest.raises(ContractViolation, match="status"):
        contract.validate("GET", "/health", 200, _headers(), b'{"state":"ok"}')


def test_T_P2_17_validation_errors_are_documented_as_problems(contract: OpenApiContract) -> None:
    body = (
        b'{"type":"about:blank","title":"Unprocessable Content","status":422,'
        b'"code":"invalid_request","errors":[{"loc":["body"],"msg":"x","type":"missing"}]}'
    )
    contract.validate("PATCH", "/v1/company", 422, _headers("application/problem+json"), body)


def test_T_P2_17_undocumented_content_type_is_reported(contract: OpenApiContract) -> None:
    with pytest.raises(ContractViolation, match="content type"):
        contract.validate("GET", "/v1/company", 200, _headers("text/html"), b"<html/>")


def test_T_P2_17_path_parameters_match(contract: OpenApiContract) -> None:
    problem = b'{"type":"about:blank","title":"Not Found","status":404,"code":"not_found"}'
    contract.validate(
        "GET", "/v1/services/0b6e", 404, _headers("application/problem+json"), problem
    )
    assert ("GET", "/v1/services/{service_id}", 404) in contract.checked


async def test_T_P2_17_the_api_test_client_checks_every_response(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    await api.get("/v1/company", headers=tenant_a.headers())
    await api.get("/v1/company", headers={})
    checked = api.contract.checked  # type: ignore[attr-defined]
    assert ("GET", "/v1/company", 200) in checked
    assert ("GET", "/v1/company", 401) in checked
