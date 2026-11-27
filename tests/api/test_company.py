"""T-P2-07: company settings and policy defaults (SPEC 7, 10.2 `GET/PATCH /v1/company`)."""

from typing import Any

import httpx
import pytest

from tests.api.conftest import ApiTenant, bearer

VALID_NO_SHOW = {
    "counts_late_cancellation": True,
    "window_months": 6,
    "actions": [
        {"count": 1, "action": "warn"},
        {"count": 3, "action": "limit_active", "limit": 1},
        {"count": 5, "action": "block"},
    ],
    "prepaid_exempt": False,
}
NO_SHOW_ACTIONS: list[dict[str, Any]] = VALID_NO_SHOW["actions"]  # type: ignore[assignment]
VALID_WAITLIST = {
    "offer_mode": "sequential",
    "batch_size": 3,
    "priority": "most_recent",
    "offer_window_near_minutes": 20,
    "offer_window_far_minutes": 120,
    "near_threshold_hours": 12,
    "max_offers_per_entry_per_day": 2,
    "waitlist_first": False,
}
VALID_RETENTION = {
    "messages_days": 30,
    "appointments_months": 12,
    "waitlist_days": 10,
    "notifications_days": 30,
    "audit_months": 12,
    "security_events_months": 12,
    "inactive_clients_months": 12,
}


async def test_T_P2_07_get_company_returns_section_7_defaults(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    response = await api.get("/v1/company", headers=tenant_a.headers())
    assert response.status_code == 200, response.text
    company = response.json()
    assert company["id"] == str(tenant_a.company_id)
    assert company["time_zone"] == "Europe/Bucharest"
    assert company["hold_minutes"] == 5
    assert company["min_lead_minutes"] == 120
    assert company["max_horizon_days"] == 60
    assert company["slots_shown"] == 6
    assert company["reminder_offsets_minutes"] == [1440, 120]
    assert company["quiet_hours_start"] == "21:00:00"
    assert company["quiet_hours_end"] == "08:00:00"
    assert company["deadline_policy"] == "keep_unconfirmed"
    assert company["notification_fallback"] == ["whatsapp", "sms", "email"]
    assert company["waitlist_policy"]["offer_mode"] == "batch"
    assert company["no_show_policy"]["actions"][1] == {
        "count": 2,
        "action": "limit_active",
        "limit": 1,
    }
    assert company["status"] == "active"


async def test_T_P2_07_patch_changes_only_given_fields(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    patch = {
        "hold_minutes": 10,
        "time_zone": "Europe/Paris",
        "supported_languages": ["ro", "en"],
        "reminder_offsets_minutes": [2880, 60],
        "quiet_hours_start": "22:30",
        "deadline_policy": "auto_cancel",
        "notification_fallback": ["email", "sms"],
        "no_show_policy": VALID_NO_SHOW,
        "waitlist_policy": VALID_WAITLIST,
        "retention_policy": VALID_RETENTION,
        "inbox_email": "desk@clinic.example.eu",
        "staff_whatsapp_e164": "+40712345678",
        "location_mode": "per_schedule_block",
    }
    response = await api.patch("/v1/company", headers=tenant_a.headers(), json=patch)
    assert response.status_code == 200, response.text
    stored = (await api.get("/v1/company", headers=tenant_a.headers())).json()
    expected = {
        **patch,
        "quiet_hours_start": "22:30:00",
        # responses always carry `limit` and the optional instructions (Phase 6), null
        # where they do not apply
        "no_show_policy": {
            **VALID_NO_SHOW,
            "actions": [{"limit": None, **a} for a in NO_SHOW_ACTIONS],
            "restricted_client_instructions": None,
        },
    }
    for field, value in expected.items():
        assert stored[field] == value, field
    assert stored["min_lead_minutes"] == 120  # untouched


async def test_T_P2_07_admin_api_key_may_patch(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    key = await tenant_a.api_key(("admin",))
    response = await api.patch("/v1/company", headers=bearer(key), json={"slots_shown": 4})
    assert response.status_code == 200, response.text
    assert response.json()["slots_shown"] == 4


@pytest.mark.parametrize(
    "patch",
    [
        pytest.param({"hold_minutes": 0}, id="hold_minutes-0"),
        pytest.param({"hold_minutes": None}, id="hold_minutes-null"),
        pytest.param({"hold_minutes": "five"}, id="hold_minutes-text"),
        pytest.param({"hold_minutes": 2**31}, id="hold_minutes-overflow"),
        pytest.param({"slots_shown": 0}, id="slots_shown-0"),
        pytest.param({"min_lead_minutes": -1}, id="min_lead-negative"),
        pytest.param({"max_horizon_days": 0}, id="max_horizon-0"),
        pytest.param({"confirmation_deadline_minutes": -1}, id="deadline-negative"),
        pytest.param({"cancellation_cutoff_minutes": -1}, id="cutoff-negative"),
        pytest.param({"max_active_per_client_service": 0}, id="max_active-0"),
        pytest.param({"max_waitlist_per_client": -1}, id="max_waitlist-negative"),
        pytest.param({"session_idle_minutes": 0}, id="idle-0"),
        pytest.param({"max_turns_per_session": 0}, id="turns-0"),
        pytest.param({"deadline_policy": "maybe"}, id="deadline_policy"),
        pytest.param({"location_mode": "roaming"}, id="location_mode"),
        pytest.param({"notification_fallback": []}, id="fallback-empty"),
        pytest.param({"notification_fallback": ["fax"]}, id="fallback-unknown"),
        pytest.param({"notification_fallback": ["sms", "sms"]}, id="fallback-duplicate"),
        pytest.param({"notification_fallback": ["chat"]}, id="fallback-not-notifiable"),
        pytest.param({"reminder_offsets_minutes": [0]}, id="offset-0"),
        pytest.param({"reminder_offsets_minutes": [60, 60]}, id="offset-duplicate"),
        pytest.param({"time_zone": "Mars/Olympus"}, id="time_zone"),
        pytest.param({"quiet_hours_start": "25:00"}, id="quiet_hours"),
        pytest.param({"default_language": "Romanian"}, id="language"),
        pytest.param({"supported_languages": ["ro", "x"]}, id="languages"),
        pytest.param({"inbox_email": "not-an-email"}, id="inbox_email"),
        pytest.param({"staff_whatsapp_e164": "0712345678"}, id="whatsapp-not-e164"),
        pytest.param({"slug": "other"}, id="slug-not-patchable"),
        pytest.param({"status": "suspended"}, id="status-not-patchable"),
        pytest.param({"no_show_policy": {**VALID_NO_SHOW, "window_months": 0}}, id="no_show"),
        pytest.param(
            {
                "no_show_policy": {
                    **VALID_NO_SHOW,
                    "actions": [{"count": 2, "action": "limit_active"}],
                }
            },
            id="no_show-limit-missing",
        ),
        pytest.param(
            {
                "no_show_policy": {
                    **VALID_NO_SHOW,
                    "actions": [{"count": 1, "action": "warn", "limit": 1}],
                }
            },
            id="no_show-limit-on-warn",
        ),
        pytest.param({"waitlist_policy": {**VALID_WAITLIST, "batch_size": 0}}, id="waitlist"),
        pytest.param(
            {"waitlist_policy": {**VALID_WAITLIST, "offer_mode": "lottery"}}, id="waitlist-mode"
        ),
        pytest.param({"waitlist_policy": {"offer_mode": "batch"}}, id="waitlist-partial"),
        pytest.param({"retention_policy": {**VALID_RETENTION, "messages_days": 0}}, id="retention"),
    ],
)
async def test_T_P2_07_invalid_policy_fields_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, patch: dict[str, Any]
) -> None:
    before = (await api.get("/v1/company", headers=tenant_a.headers())).json()
    response = await api.patch("/v1/company", headers=tenant_a.headers(), json=patch)
    assert response.status_code == 422, response.text
    problem = response.json()
    assert problem["code"] == "invalid_request"
    field = next(iter(patch))
    assert any(error["loc"][:2] == ["body", field] for error in problem["errors"]), problem
    after = (await api.get("/v1/company", headers=tenant_a.headers())).json()
    assert after == before


async def test_T_P2_07_nullable_contacts_can_be_cleared(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    headers = tenant_a.headers()
    await api.patch("/v1/company", headers=headers, json={"inbox_email": "a@b.eu"})
    response = await api.patch("/v1/company", headers=headers, json={"inbox_email": None})
    assert response.status_code == 200, response.text
    assert response.json()["inbox_email"] is None
