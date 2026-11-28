"""Message templates (T-P2-13), webhook endpoints (T-P2-14) and the model registry (T-P2-15)."""

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.crypto import SecretBox
from tests.api.conftest import WEBHOOK_KEY, ApiTenant, bearer

TEMPLATE = {
    "key": "reminder",
    "channel": "sms",
    "language": "ro",
    "body": "Programare {{service}} la {{start_local}} ({{time_zone}}). Ref {{reference_code}}",
}


# --- T-P2-13 -------------------------------------------------------------------------------


async def test_T_P2_13_template_upsert_is_unique_per_key_channel_language(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    first = await api.put("/v1/message-templates", headers=tenant_a.headers(), json=TEMPLATE)
    assert first.status_code == 200, first.text
    second = await api.put(
        "/v1/message-templates",
        headers=tenant_a.headers(),
        json={**TEMPLATE, "body": "Nou {{service}}"},
    )
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["body"] == "Nou {{service}}"
    english = await api.put(
        "/v1/message-templates", headers=tenant_a.headers(), json={**TEMPLATE, "language": "en"}
    )
    assert english.json()["id"] != first.json()["id"]
    listing = await api.get(
        "/v1/message-templates", headers=tenant_a.headers(), params={"key": "reminder"}
    )
    assert sorted(t["language"] for t in listing.json()["items"]) == ["en", "ro"]
    assert all(t["approved"] for t in listing.json()["items"])


async def test_T_P2_13_templates_are_per_company(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    await api.put("/v1/message-templates", headers=tenant_a.headers(), json=TEMPLATE)
    listing = await api.get("/v1/message-templates", headers=tenant_b.headers())
    assert listing.json()["items"] == []


@pytest.mark.parametrize(
    "body",
    [
        {**TEMPLATE, "key": "birthday_wishes"},
        {**TEMPLATE, "channel": "fax"},
        {**TEMPLATE, "body": ""},
        {**TEMPLATE, "body": "Hello {{first_name}}"},
        {**TEMPLATE, "channel": "email"},  # email needs a subject
        {**TEMPLATE, "whatsapp_template_name": "reminder_v1"},  # only for WhatsApp
        {**TEMPLATE, "language": "Romanian"},
    ],
)
async def test_T_P2_13_invalid_templates_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    response = await api.put("/v1/message-templates", headers=tenant_a.headers(), json=body)
    assert response.status_code == 422


async def test_T_P2_13_email_and_whatsapp_templates(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    email = {**TEMPLATE, "channel": "email", "subject": "Reminder: {{service}}"}
    assert (
        await api.put("/v1/message-templates", headers=tenant_a.headers(), json=email)
    ).status_code == 200
    whatsapp = {**TEMPLATE, "channel": "whatsapp", "whatsapp_template_name": "reminder_v1"}
    response = await api.put("/v1/message-templates", headers=tenant_a.headers(), json=whatsapp)
    assert response.json()["whatsapp_template_name"] == "reminder_v1"


# --- T-P2-14 -------------------------------------------------------------------------------

ENDPOINT = {"url": "https://hooks.clinic.eu/appointments", "event_types": ["appointment.booked"]}


async def test_T_P2_14_secret_shown_once_and_stored_encrypted(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    response = await api.post("/v1/webhook-endpoints", headers=tenant_a.headers(), json=ENDPOINT)
    assert response.status_code == 201, response.text
    created = response.json()
    secret = created["secret"]
    assert secret.startswith("whsec_")
    assert len(secret) >= 38

    listing = await api.get("/v1/webhook-endpoints", headers=tenant_a.headers())
    assert secret not in listing.text
    assert "secret" not in listing.json()["items"][0]

    stored = await db_connection.scalar(
        text("SELECT secret_ciphertext FROM webhook_endpoints WHERE id = :i"), {"i": created["id"]}
    )
    assert secret.encode() not in bytes(stored)
    assert SecretBox.from_base64(WEBHOOK_KEY).decrypt(bytes(stored)) == secret


@pytest.mark.parametrize(
    "body",
    [
        {**ENDPOINT, "url": "http://hooks.clinic.eu/x"},
        {**ENDPOINT, "url": "ftp://hooks.clinic.eu"},
        {**ENDPOINT, "url": "https://"},
        {**ENDPOINT, "url": "https://10.0.0.5:8443/"},  # private network (SSRF)
        {**ENDPOINT, "url": "https://127.0.0.1/x"},
        {**ENDPOINT, "url": "https://169.254.169.254/latest/meta-data"},
        {**ENDPOINT, "url": "https://[::1]/x"},
        {**ENDPOINT, "url": "https://localhost/x"},
        {**ENDPOINT, "url": "https://api.localhost/x"},
        {**ENDPOINT, "event_types": []},
        {**ENDPOINT, "event_types": ["appointment.exploded"]},
        {**ENDPOINT, "event_types": ["appointment.booked", "appointment.booked"]},
    ],
)
async def test_T_P2_14_url_must_be_https_and_events_known(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    response = await api.post("/v1/webhook-endpoints", headers=tenant_a.headers(), json=body)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


async def test_T_P2_14_patch_and_delete(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    created = (
        await api.post("/v1/webhook-endpoints", headers=tenant_a.headers(), json=ENDPOINT)
    ).json()
    path = f"/v1/webhook-endpoints/{created['id']}"
    patched = await api.patch(
        path,
        headers=tenant_a.headers(),
        json={"event_types": ["appointment.booked", "inbox_item.created"], "active": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["event_types"] == ["appointment.booked", "inbox_item.created"]
    assert "secret" not in patched.json()
    bad = await api.patch(path, headers=tenant_a.headers(), json={"url": "http://x.eu"})
    assert bad.status_code == 422
    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 204
    listing = (await api.get("/v1/webhook-endpoints", headers=tenant_a.headers())).json()["items"]
    assert listing[0]["active"] is False


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/webhook-endpoints"),
        ("POST", "/v1/webhook-endpoints"),
        ("PATCH", "/v1/webhook-endpoints/00000000-0000-4000-8000-000000000000"),
        ("DELETE", "/v1/webhook-endpoints/00000000-0000-4000-8000-000000000000"),
    ],
)
async def test_T_P2_35_api_keys_need_a_user_token_for_webhook_endpoints(
    api: httpx.AsyncClient, tenant_a: ApiTenant, method: str, path: str
) -> None:
    key = await tenant_a.api_key(("admin",))
    response = await api.request(method, path, headers=bearer(key), json=ENDPOINT)
    assert response.status_code == 403
    assert response.json()["code"] == "user_token_required"


async def test_T_P2_14_delivery_log_lists_the_companys_deliveries(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant, db_connection: Any
) -> None:
    created = (
        await api.post("/v1/webhook-endpoints", headers=tenant_a.headers(), json=ENDPOINT)
    ).json()
    for status in ("delivered", "dead"):
        await db_connection.execute(
            text(
                "INSERT INTO webhook_deliveries (company_id, endpoint_id, event_id, event_type, "
                "payload, status, attempts) VALUES (:c, :e, :ev, 'appointment.booked', '{}', :s, 8)"
            ),
            {"c": tenant_a.company_id, "e": created["id"], "ev": uuid.uuid4(), "s": status},
        )
    dead = await api.get(
        "/v1/webhook-deliveries", headers=tenant_a.headers(), params={"status": "dead"}
    )
    assert dead.status_code == 200, dead.text
    assert [d["status"] for d in dead.json()["items"]] == ["dead"]
    everything = await api.get("/v1/webhook-deliveries", headers=tenant_a.headers())
    assert len(everything.json()["items"]) == 2
    assert (await api.get("/v1/webhook-deliveries", headers=tenant_b.headers())).json()[
        "items"
    ] == []


# --- T-P2-15 -------------------------------------------------------------------------------

OVERRIDE = {
    "provider": "ollama",
    "model": "qwen3:8b",
    "base_url": "http://ollama:11434",
    "temperature": 0,
}


@pytest.fixture
async def global_model(db_connection: Any) -> None:
    await db_connection.execute(
        text(
            "INSERT INTO model_registry (company_id, node, provider, model, temperature) "
            "VALUES (NULL, 'understand_message', 'anthropic', 'claude-haiku-5-5', 0.2)"
        )
    )


def _entry(items: list[dict[str, Any]], node: str) -> dict[str, Any]:
    return next(i for i in items if i["node"] == node)


async def test_T_P2_15_company_override_shadows_global_and_delete_restores(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant, global_model: None
) -> None:
    path = "/v1/model-registry/understand_message"
    before = _entry(
        (await api.get("/v1/model-registry", headers=tenant_a.headers())).json()["items"],
        "understand_message",
    )
    assert (before["source"], before["provider"], before["model"]) == (
        "global",
        "anthropic",
        "claude-haiku-5-5",
    )

    put = await api.put(path, headers=tenant_a.headers(), json=OVERRIDE)
    assert put.status_code == 200, put.text
    assert put.json()["source"] == "company"
    shadowed = _entry(
        (await api.get("/v1/model-registry", headers=tenant_a.headers())).json()["items"],
        "understand_message",
    )
    assert (shadowed["source"], shadowed["provider"], shadowed["model"]) == (
        "company",
        "ollama",
        "qwen3:8b",
    )
    other = _entry(
        (await api.get("/v1/model-registry", headers=tenant_b.headers())).json()["items"],
        "understand_message",
    )
    assert other["source"] == "global"

    updated = await api.put(
        path, headers=tenant_a.headers(), json={**OVERRIDE, "model": "qwen3:14b"}
    )
    assert updated.json()["model"] == "qwen3:14b"

    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 204
    restored = _entry(
        (await api.get("/v1/model-registry", headers=tenant_a.headers())).json()["items"],
        "understand_message",
    )
    assert (restored["source"], restored["model"]) == ("global", "claude-haiku-5-5")
    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 404


@pytest.mark.parametrize(
    ("node", "body"),
    [
        ("make_coffee", OVERRIDE),
        ("understand_message", {**OVERRIDE, "provider": "acme"}),
        ("understand_message", {**OVERRIDE, "temperature": 2.5}),
        ("understand_message", {**OVERRIDE, "max_tokens": 0}),
        ("understand_message", {"provider": "openai_compatible", "model": "mistral-small"}),
        ("understand_message", {**OVERRIDE, "model": ""}),
    ],
)
async def test_T_P2_15_invalid_assignments_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, node: str, body: dict[str, Any]
) -> None:
    response = await api.put(f"/v1/model-registry/{node}", headers=tenant_a.headers(), json=body)
    assert response.status_code == 422


async def test_T_P5_01_key_specific_placeholders_in_template_upsert(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    code = {**TEMPLATE, "key": "verification_code", "body": "Cod {{code}} ({{code_minutes}})"}
    accepted = await api.put("/v1/message-templates", headers=tenant_a.headers(), json=code)
    assert accepted.status_code == 200, accepted.text
    misplaced = {**TEMPLATE, "body": "Cod {{code}}"}  # `code` belongs to verification_code
    rejected = await api.put("/v1/message-templates", headers=tenant_a.headers(), json=misplaced)
    assert rejected.status_code == 422
    for key in ("past_cutoff", "reschedule_requested"):
        reply = await api.put(
            "/v1/message-templates", headers=tenant_a.headers(), json={**TEMPLATE, "key": key}
        )
        assert reply.status_code == 200, reply.text
