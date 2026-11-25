import json
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from appointments.config import Settings
from appointments.main import create_app

TOKEN = "eyJhbGciOiJSUzI1NiJ9.secret-payload.signature"


def log_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


@pytest.fixture
def app_client(settings: Settings) -> TestClient:
    app = create_app(settings)

    @app.get("/probe")
    async def probe() -> dict[str, str]:
        logging.getLogger("appointments.probe").info("inside handler")
        return {"ok": "yes"}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("kaput")

    return TestClient(app, raise_server_exceptions=False)


def test_T_P0_06_logs_are_json_with_request_id(
    app_client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    response = app_client.get("/probe")
    request_id = response.headers["x-request-id"]
    lines = log_lines(capsys)
    assert lines, "expected log output"
    access = [line for line in lines if line["message"] == "request completed"]
    assert len(access) == 1
    assert access[0]["request_id"] == request_id
    assert access[0]["method"] == "GET"
    assert access[0]["path"] == "/probe"
    assert access[0]["status"] == 200
    assert {"timestamp", "level", "logger"} <= access[0].keys()


def test_T_P0_06_logs_inside_handler_carry_request_id(
    app_client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    request_id = app_client.get("/probe").headers["x-request-id"]
    inner = [line for line in log_lines(capsys) if line["message"] == "inside handler"]
    assert inner == [inner[0]]
    assert inner[0]["request_id"] == request_id


def test_T_P0_06_incoming_request_id_reused_when_valid(app_client: TestClient) -> None:
    ok = app_client.get("/probe", headers={"X-Request-ID": "abc-123_X.y"})
    assert ok.headers["x-request-id"] == "abc-123_X.y"
    bad = app_client.get("/probe", headers={"X-Request-ID": "no spaces\nor newlines"})
    assert bad.headers["x-request-id"] != "no spaces\nor newlines"
    assert len(bad.headers["x-request-id"]) == 32


@pytest.mark.parametrize("path", ["/probe", "/v1/unknown", "/boom", "/health"])
def test_T_P0_06_authorization_header_never_logged(
    app_client: TestClient, capsys: pytest.CaptureFixture[str], path: str
) -> None:
    app_client.get(path, headers={"Authorization": f"Bearer {TOKEN}"})
    output = capsys.readouterr().out
    assert output
    assert TOKEN not in output
    assert "secret-payload" not in output
    assert "authorization" not in output.lower()


def test_T_P0_06_unhandled_error_logged_with_request_id_and_status_500(
    app_client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    response = app_client.get("/boom")
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    request_id = response.headers["x-request-id"]
    lines = log_lines(capsys)
    error = [line for line in lines if line["level"] == "ERROR"]
    assert error
    assert error[0]["request_id"] == request_id
    access = [line for line in lines if line["message"] == "request completed"]
    assert access[0]["status"] == 500


def test_T_P0_06_sensitive_extra_fields_are_redacted(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    create_app(settings)
    logging.getLogger("appointments.test").warning(
        "with extras",
        extra={"headers": {"Authorization": TOKEN, "accept": "json"}, "api_key": "apk_x"},
    )
    (line,) = [line for line in log_lines(capsys) if line["message"] == "with extras"]
    assert line["headers"] == {"Authorization": "[redacted]", "accept": "json"}
    assert line["api_key"] == "[redacted]"
    assert line.get("request_id") is None


def test_T_P0_06_uvicorn_color_message_dropped(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    create_app(settings)
    logging.getLogger("uvicorn.error").info(
        "Started", extra={"color_message": "Started \x1b[36m1\x1b[0m"}
    )
    (line,) = [line for line in log_lines(capsys) if line["message"] == "Started"]
    assert "color_message" not in line
    assert line["logger"] == "uvicorn.error"
