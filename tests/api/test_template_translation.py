"""T-P9-05: the template translation job creates unapproved drafts per language
(`POST /v1/message-templates/translate`, SPEC 10.2 Admin, 9, BR-13).

The source of each (key, channel) is the company's approved template in its default
language, else the built-in English default. The `translate_templates` model returns the
translated subject and body; drafts keep exactly the source's placeholders, never replace an
approved template, and are not used for sending until approved.
"""

from typing import Any

import httpx
from pydantic import ValidationError

from appointments.domain.templates import default_template
from tests.api.conftest import ApiTenant, bearer
from tests.fakes.chat_model import FakeChatModel, FakeChatModelFactory

URL = "/v1/message-templates/translate"
NODE = "translate_templates"
DE_SMS = (
    "{{company}}: Erinnerung: {{service}} bei {{resource}} am {{start_local}} ({{time_zone}}) "
    "({{reference_code}}). Antworten Sie 1, 2 oder 3."
)


def _model(chat_models: FakeChatModelFactory) -> FakeChatModel:
    return chat_models.for_node_model(NODE)


async def _translate(
    api: httpx.AsyncClient, tenant: ApiTenant, expect: int = 200, **body: Any
) -> dict[str, Any]:
    response = await api.post(URL, json=body, headers=tenant.headers())
    assert response.status_code == expect, response.text
    result: dict[str, Any] = response.json()
    return result


async def _templates(api: httpx.AsyncClient, tenant: ApiTenant, **filters: str) -> list[Any]:
    response = await api.get("/v1/message-templates", params=filters, headers=tenant.headers())
    items: list[Any] = response.json()["items"]
    return items


def _reminder_sms(body: str) -> dict[str, Any]:
    return {"subject": None, "body": body}


async def test_T_P9_05_drafts_from_the_built_in_default_per_language(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    model = _model(chat_models)
    fr_sms = (
        "{{company}} : rappel : {{service}} avec {{resource}} le {{start_local}} "
        "({{time_zone}}) ({{reference_code}}). Répondez 1, 2 ou 3."
    )
    email = {"subject": "Erinnerung", "body": default_template("reminder", "email").body}
    model.script(_reminder_sms(DE_SMS), email, _reminder_sms(fr_sms), email | {"subject": "Rappel"})

    result = await _translate(
        api, tenant_a, languages=["de", "fr"], keys=["reminder"], channels=["sms", "email"]
    )

    drafts = {(t["language"], t["channel"]): t for t in result["items"]}
    assert set(drafts) == {("de", "sms"), ("de", "email"), ("fr", "sms"), ("fr", "email")}
    assert all(t["approved"] is False for t in result["items"])
    assert drafts[("de", "sms")]["body"] == DE_SMS
    assert drafts[("fr", "email")]["subject"] == "Rappel"
    assert result["skipped"] == []
    stored = await _templates(api, tenant_a, key="reminder", language="de")
    assert {(t["channel"], t["approved"]) for t in stored} == {("sms", False), ("email", False)}
    first = model.calls[0]
    assert default_template("reminder", "sms").body in first.user
    assert "en" in first.system
    assert "de" in first.system
    assert "{{" in first.system  # told to keep placeholders


async def test_T_P9_05_source_is_the_companys_approved_default_language_template(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    ro_body = "Programare {{service}} la {{start_local}} ({{time_zone}})."
    source = {"key": "reminder", "channel": "sms", "language": "ro", "body": ro_body}
    await api.put("/v1/message-templates", json=source, headers=tenant_a.headers())
    _model(chat_models).script(
        _reminder_sms("Termin {{service}} am {{start_local}} ({{time_zone}}).")
    )

    await _translate(api, tenant_a, languages=["de"], keys=["reminder"], channels=["sms"])

    (prompt,) = _model(chat_models).calls
    assert ro_body in prompt.user
    assert "ro" in prompt.system


async def test_T_P9_05_approved_templates_are_kept_and_drafts_replaced(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    approved = {"key": "reminder", "channel": "sms", "language": "de", "body": "Mein {{service}}"}
    await api.put("/v1/message-templates", json=approved, headers=tenant_a.headers())
    draft = {**approved, "channel": "whatsapp", "body": "Alt {{service}}", "approved": False}
    await api.put("/v1/message-templates", json=draft, headers=tenant_a.headers())
    whatsapp = default_template("reminder", "whatsapp").body.replace("Reply", "Antworten")
    _model(chat_models).script(_reminder_sms(whatsapp))

    result = await _translate(
        api, tenant_a, languages=["de"], keys=["reminder"], channels=["sms", "whatsapp"]
    )

    assert result["skipped"] == [
        {"key": "reminder", "channel": "sms", "language": "de", "reason": "approved_exists"}
    ]
    (replaced,) = result["items"]
    assert (replaced["channel"], replaced["body"], replaced["approved"]) == (
        "whatsapp",
        whatsapp,
        False,
    )
    assert len(_model(chat_models).calls) == 1  # no model call for the approved one
    sms = await _templates(api, tenant_a, key="reminder", channel="sms", language="de")
    assert sms[0]["body"] == "Mein {{service}}"


async def test_T_P9_05_bad_translations_are_skipped_with_a_reason(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    model = _model(chat_models)
    model.script(
        _reminder_sms("Termin {{dienst}} am {{start_local}}"),  # placeholder renamed
        {"subject": None, "body": "Erinnerung ohne Betreff {{service}}"},  # email needs one
        ValidationError.from_exception_data("TranslatedTemplate", []),  # invalid output
    )
    result = await _translate(
        api,
        tenant_a,
        languages=["de"],
        keys=["reminder", "booking_confirmed"],
        channels=["sms", "email"],
    )
    reasons = {(s["key"], s["channel"]): s["reason"] for s in result["skipped"]}
    assert reasons[("reminder", "sms")] == "placeholders_changed"
    assert reasons[("reminder", "email")] == "invalid_output"
    assert reasons[("booking_confirmed", "sms")] == "invalid_output"
    assert reasons[("booking_confirmed", "email")] == "model_unavailable"  # nothing scripted
    assert result["items"] == []
    assert await _templates(api, tenant_a, language="de") == []


async def test_T_P9_05_the_source_language_is_not_translated(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    result = await _translate(api, tenant_a, languages=["en"], keys=["reminder"], channels=["sms"])
    assert result["skipped"] == [
        {"key": "reminder", "channel": "sms", "language": "en", "reason": "same_language"}
    ]
    assert _model(chat_models).calls == []


async def test_T_P9_05_all_keys_and_channels_by_default(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    chat_models.unavailable.add(NODE)
    result = await _translate(api, tenant_a, languages=["de"])
    assert len(result["skipped"]) == 17 * 3  # every key on whatsapp, sms and email
    assert {s["reason"] for s in result["skipped"]} == {"model_unavailable"}


async def test_T_P9_05_request_validation_and_scope(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    await _translate(api, tenant_a, expect=422, languages=[])
    await _translate(api, tenant_a, expect=422, languages=["de"], keys=["nope"])
    staff = await api.post(URL, json={"languages": ["de"]}, headers=tenant_a.headers(("staff",)))
    assert staff.status_code == 403
    key = await tenant_a.api_key(("admin",))
    by_key = await api.post(
        URL,
        json={"languages": ["de"], "keys": ["reminder"], "channels": ["sms"]},
        headers=bearer(key),
    )
    assert by_key.status_code == 200  # not a BR-23 operation


async def test_T_P9_05_drafts_are_not_used_for_sending(
    api: httpx.AsyncClient, tenant_a: ApiTenant, chat_models: FakeChatModelFactory
) -> None:
    from appointments.services import notifications

    _model(chat_models).script(_reminder_sms(DE_SMS))
    await _translate(api, tenant_a, languages=["de"], keys=["reminder"], channels=["sms"])

    company = await notifications.company_row(tenant_a.conn, tenant_a.company_id)
    found = await notifications.find_template(tenant_a.conn, company, "reminder", "sms", "de")
    assert found == default_template("reminder", "sms")
