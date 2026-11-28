"""T-D-09: API responses carry the security headers of DEPLOYMENT.md 10; authenticated
responses are `no-store`."""

from collections.abc import Mapping

import httpx
from fastapi.testclient import TestClient

from appointments.config import Settings
from appointments.main import create_app
from tests.api.conftest import ApiTenant

HSTS = "max-age=31536000; includeSubDomains"


def _assert_common(headers: Mapping[str, str]) -> None:
    assert headers["strict-transport-security"] == HSTS
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"


def test_T_D_09_json_responses_carry_security_headers(client: TestClient) -> None:
    response = client.get("/health")
    _assert_common(response.headers)
    assert response.headers["content-security-policy"] == "default-src 'none'"


def test_T_D_09_problem_responses_carry_security_headers(client: TestClient) -> None:
    response = client.get("/v1/does-not-exist")
    assert response.headers["content-type"].startswith("application/problem+json")
    _assert_common(response.headers)
    assert response.headers["content-security-policy"] == "default-src 'none'"


def test_T_D_09_unauthenticated_responses_are_not_forced_no_store(client: TestClient) -> None:
    assert "no-store" not in client.get("/health").headers.get("cache-control", "")


def test_T_D_09_docs_html_keeps_working_without_json_csp(client: TestClient) -> None:
    response = client.get("/docs")
    _assert_common(response.headers)
    assert "content-security-policy" not in response.headers


async def test_T_D_09_authenticated_responses_are_no_store(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    response = await api.get("/v1/company", headers=tenant_a.headers())
    assert response.status_code == 200
    _assert_common(response.headers)
    assert response.headers["cache-control"] == "no-store"


async def test_T_D_09_rejected_credentials_are_no_store(api: httpx.AsyncClient) -> None:
    response = await api.get("/v1/company", headers={"Authorization": "Bearer nonsense"})
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"


async def test_T_D_09_client_token_responses_are_no_store(api: httpx.AsyncClient) -> None:
    response = await api.get("/v1/appointments/by-reference/NOPE", headers={"X-Client-Token": "x"})
    assert response.headers["cache-control"] == "no-store"


def test_T_D_09_crash_500_carries_security_headers(settings: Settings) -> None:
    app = create_app(settings)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail")

    response = TestClient(app, raise_server_exceptions=False).get(
        "/boom", headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 500
    _assert_common(response.headers)
    assert response.headers["content-security-policy"] == "default-src 'none'"
    assert response.headers["cache-control"] == "no-store"
