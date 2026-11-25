from fastapi import HTTPException
from fastapi.testclient import TestClient

from appointments.config import Settings
from appointments.main import create_app


def test_T_P0_02_unknown_route_is_404_problem_json(client: TestClient) -> None:
    response = client.get("/v1/does-not-exist")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "not_found"
    assert body["status"] == 404
    assert body["type"] == "about:blank"
    assert body["title"] == "Not Found"
    assert body["instance"] == "/v1/does-not-exist"


def test_T_P0_02_wrong_method_is_405_problem_json(client: TestClient) -> None:
    response = client.post("/health")
    assert response.status_code == 405
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "invalid_request"
    assert "GET" in response.headers["allow"]


def test_T_P0_02_validation_error_is_422_invalid_request(settings: Settings) -> None:
    app = create_app(settings)

    @app.get("/probe")
    async def probe(number: int) -> dict[str, int]:
        return {"number": number}

    response = TestClient(app).get("/probe", params={"number": "secret-value"})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "invalid_request"
    assert body["errors"][0]["loc"] == ["query", "number"]
    assert "secret-value" not in response.text  # input values are not echoed


def test_T_P0_02_unhandled_error_is_500_problem_json_without_internals(
    settings: Settings,
) -> None:
    app = create_app(settings)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail")

    response = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Internal Server Error"
    assert response.json()["code"] == "internal_error"
    assert "internal detail" not in response.text


def test_T_P0_02_http_exception_detail_and_headers_kept(settings: Settings) -> None:
    app = create_app(settings)

    @app.get("/limited")
    async def limited() -> None:
        raise HTTPException(429, detail="Slow down", headers={"Retry-After": "30"})

    response = TestClient(app).get("/limited")
    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert response.json()["detail"] == "Slow down"
    assert response.headers["retry-after"] == "30"
