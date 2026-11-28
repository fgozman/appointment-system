"""T-P2-17: responses match the generated OpenAPI document."""

from typing import Any

import httpx
import pytest

from appointments.config import Settings
from appointments.main import create_app
from tests.api.conftest import UNREACHABLE_DB, ApiTenant
from tests.api.contract import ContractViolation, OpenApiContract
from tests.integration import factories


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


async def test_T_P2_17_every_admin_response_matches_the_openapi_schema(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    """Walk every Admin operation once; the client validates each response."""
    h = tenant_a.headers()

    async def call(method: str, path: str, body: Any = None, **params: Any) -> Any:
        response = await api.request(method, path, headers=h, json=body, params=params or None)
        assert response.status_code < 300, (method, path, response.text)
        return response.json() if response.content else None

    await call("GET", "/v1/company")
    await call("PATCH", "/v1/company", {"slots_shown": 5})
    category = await call("POST", "/v1/service-categories", {"name": "Clinic"})
    await call("GET", "/v1/service-categories")
    await call("PATCH", f"/v1/service-categories/{category['id']}", {"name": "Clinics"})
    location = await call("POST", "/v1/locations", {"name": "Cabinet 1"})
    await call("GET", "/v1/locations")
    await call("PATCH", f"/v1/locations/{location['id']}", {"address": "Str. A 1"})
    service = await call(
        "POST",
        "/v1/services",
        {
            "name": "ORL",
            "slot_type": "interval",
            "duration_minutes": 20,
            "category_id": category["id"],
            "fee_amount": "100.00",
            "fee_currency": "RON",
            "fee_kind": "price",
            "no_show_policy": {
                "counts_late_cancellation": False,
                "window_months": 6,
                "actions": [{"count": 2, "action": "limit_active", "limit": 1}],
                "prepaid_exempt": True,
            },
        },
    )
    await call("GET", "/v1/services")
    await call("GET", f"/v1/services/{service['id']}")
    await call("PATCH", f"/v1/services/{service['id']}", {"hold_minutes": 10})
    resource = await call(
        "POST",
        "/v1/resources",
        {"kind": "person", "name": "Dr. A", "default_location_id": location["id"]},
    )
    await call("GET", "/v1/resources")
    await call("GET", f"/v1/resources/{resource['id']}")
    await call("PATCH", f"/v1/resources/{resource['id']}", {"capacity": 1})
    await call("PUT", f"/v1/services/{service['id']}/resources", {"resource_ids": [resource["id"]]})
    await call("GET", f"/v1/services/{service['id']}/resources")
    block = await call(
        "POST",
        f"/v1/resources/{resource['id']}/schedule-blocks",
        {"weekday": 1, "start": "09:00", "end": "12:00", "valid_from": "2026-03-01"},
    )
    await call("GET", f"/v1/resources/{resource['id']}/schedule-blocks")
    exception = await call(
        "POST",
        "/v1/schedule-exceptions",
        {"kind": "closed", "start": "2026-03-10T08:00:00Z", "end": "2026-03-10T10:00:00Z"},
    )
    await call("GET", "/v1/schedule-exceptions")
    rule = await call(
        "POST",
        "/v1/stay-rules",
        {"room_type": "double", "date_from": "2026-07-01", "date_to": "2026-07-31"},
    )
    await call("GET", "/v1/stay-rules")
    await call(
        "PUT",
        "/v1/message-templates",
        {"key": "reminder", "channel": "sms", "language": "ro", "body": "Ref {{reference_code}}"},
    )
    await call("GET", "/v1/message-templates")
    await call(
        "POST",
        "/v1/message-templates/translate",
        {"languages": ["de"], "keys": ["reminder"], "channels": ["sms"]},
    )
    faq = await call(
        "POST", "/v1/faq-entries", {"question": "Q?", "answer": "A.", "language": "ro"}
    )
    await call("GET", "/v1/faq-entries")
    await call("PATCH", f"/v1/faq-entries/{faq['id']}", {"answer": "B."})
    endpoint = await call(
        "POST",
        "/v1/webhook-endpoints",
        {"url": "https://x.eu/h", "event_types": ["appointment.booked"]},
    )
    await call("GET", "/v1/webhook-endpoints")
    await call("PATCH", f"/v1/webhook-endpoints/{endpoint['id']}", {"active": True})
    await call("GET", "/v1/webhook-deliveries")
    from sqlalchemy import text

    dead = await db_connection.scalar(
        text(
            "INSERT INTO webhook_deliveries (company_id, endpoint_id, event_id, event_type, "
            "payload, status, attempts) VALUES (:c, :e, gen_random_uuid(), "
            "'appointment.booked', '{}', 'dead', 8) RETURNING id"
        ),
        {"c": tenant_a.company_id, "e": endpoint["id"]},
    )
    await call("POST", f"/v1/webhook-deliveries/{dead}/retry")
    await call(
        "PUT",
        "/v1/model-registry/write_reply",
        {"provider": "anthropic", "model": "claude-haiku-5-5", "temperature": 0.3},
    )
    await call("GET", "/v1/model-registry")
    client = await factories.create_client(db_connection, tenant_a.company_id, name="Ana")
    await call("GET", f"/v1/clients/{client}/export")
    await call("POST", f"/v1/clients/{client}/erasure")
    for method, path in [
        ("DELETE", "/v1/model-registry/write_reply"),
        ("DELETE", f"/v1/webhook-endpoints/{endpoint['id']}"),
        ("DELETE", f"/v1/faq-entries/{faq['id']}"),
        ("DELETE", f"/v1/stay-rules/{rule['id']}"),
        ("DELETE", f"/v1/schedule-exceptions/{exception['id']}"),
        ("DELETE", f"/v1/schedule-blocks/{block['id']}"),
        ("DELETE", f"/v1/resources/{resource['id']}"),
        ("DELETE", f"/v1/services/{service['id']}"),
        ("DELETE", f"/v1/service-categories/{category['id']}"),
    ]:
        await call(method, path)
    unused = await call("POST", "/v1/locations", {"name": "Spare"})
    await call("DELETE", f"/v1/locations/{unused['id']}")

    contract: OpenApiContract = api.contract  # type: ignore[attr-defined]
    document = api_app_document(api)
    admin_operations = {
        (method.upper(), path)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if "admin" in operation.get("tags", [])
    }
    succeeded = {(m, p) for m, p, status in contract.checked if status < 300}
    assert admin_operations - succeeded == set()


def api_app_document(api: httpx.AsyncClient) -> dict[str, Any]:
    transport = api._transport  # ASGITransport of the app under test
    app = transport.app  # type: ignore[attr-defined]
    document: dict[str, Any] = app.openapi()
    return document
