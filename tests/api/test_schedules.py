"""Schedules (SPEC 10.2, BR-18): T-P2-10 blocks, T-P2-11 exceptions, T-P2-12 stay rules."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from tests.api.conftest import ApiTenant
from tests.integration import factories

MON = {"weekday": 1, "start": "09:00", "end": "12:00", "valid_from": "2026-03-01"}


async def _post(api: httpx.AsyncClient, tenant: ApiTenant, path: str, body: Any) -> httpx.Response:
    return await api.post(path, headers=tenant.headers(), json=body)


async def _resource(
    api: httpx.AsyncClient, tenant: ApiTenant, location: str | None = None, kind: str = "person"
) -> str:
    body = {"kind": kind, "name": f"R-{uuid.uuid4().hex[:6]}", "default_location_id": location}
    return str((await _post(api, tenant, "/v1/resources", body)).json()["id"])


async def _location(api: httpx.AsyncClient, tenant: ApiTenant) -> str:
    return str((await _post(api, tenant, "/v1/locations", {"name": "Cabinet"})).json()["id"])


async def _per_block_mode(api: httpx.AsyncClient, tenant: ApiTenant) -> None:
    await api.patch(
        "/v1/company", headers=tenant.headers(), json={"location_mode": "per_schedule_block"}
    )


def _blocks(resource: str) -> str:
    return f"/v1/resources/{resource}/schedule-blocks"


# --- T-P2-10 -------------------------------------------------------------------------------


async def test_T_P2_10_blocks_are_created_and_listed(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    location = await _location(api, tenant_a)
    resource = await _resource(api, tenant_a, location)
    created = await _post(api, tenant_a, _blocks(resource), {**MON, "valid_to": "2026-06-30"})
    assert created.status_code == 201, created.text
    block = created.json()
    assert (block["start"], block["end"], block["valid_to"]) == ("09:00", "12:00", "2026-06-30")
    assert block["location_id"] == location  # fixed mode: the resource's default location
    await _post(api, tenant_a, _blocks(resource), {**MON, "start": "12:00", "end": "24:00"})
    listing = (await api.get(_blocks(resource), headers=tenant_a.headers())).json()["items"]
    assert [(b["start"], b["end"]) for b in listing] == [("09:00", "12:00"), ("12:00", "24:00")]
    assert listing[1]["valid_to"] is None


async def test_T_P2_10_overlapping_block_is_schedule_overlap(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    resource = await _resource(api, tenant_a)
    assert (await _post(api, tenant_a, _blocks(resource), MON)).status_code == 201
    clash = await _post(api, tenant_a, _blocks(resource), {**MON, "start": "11:00", "end": "13:00"})
    assert clash.status_code == 409
    assert clash.json()["code"] == "schedule_overlap"
    other_day = await _post(api, tenant_a, _blocks(resource), {**MON, "weekday": 2})
    assert other_day.status_code == 201
    later_validity = await _post(
        api, tenant_a, _blocks(resource), {**MON, "weekday": 3, "valid_from": "2027-01-01"}
    )
    assert later_validity.status_code == 201


async def test_T_P2_10_two_resources_in_one_location_is_location_conflict_fixed_mode(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    location = await _location(api, tenant_a)
    doctor_a = await _resource(api, tenant_a, location)
    doctor_b = await _resource(api, tenant_a, location)
    await _post(api, tenant_a, _blocks(doctor_a), MON)
    clash = await _post(api, tenant_a, _blocks(doctor_b), {**MON, "start": "10:00", "end": "11:00"})
    assert clash.status_code == 409
    assert clash.json()["code"] == "location_conflict"
    afternoon = await _post(
        api, tenant_a, _blocks(doctor_b), {**MON, "start": "13:00", "end": "17:00"}
    )
    assert afternoon.status_code == 201


async def test_T_P2_10_moving_a_resource_into_a_busy_location_is_location_conflict(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    busy, free = await _location(api, tenant_a), await _location(api, tenant_a)
    doctor_a = await _resource(api, tenant_a, busy)
    doctor_b = await _resource(api, tenant_a, free)
    await _post(api, tenant_a, _blocks(doctor_a), MON)
    await _post(api, tenant_a, _blocks(doctor_b), MON)
    moved = await api.patch(
        f"/v1/resources/{doctor_b}", headers=tenant_a.headers(), json={"default_location_id": busy}
    )
    assert moved.status_code == 409
    assert moved.json()["code"] == "location_conflict"
    unchanged = (await api.get(f"/v1/resources/{doctor_b}", headers=tenant_a.headers())).json()
    assert unchanged["default_location_id"] == free


async def test_T_P2_10_per_schedule_block_mode_blocks_name_their_location(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    await _per_block_mode(api, tenant_a)
    location = await _location(api, tenant_a)
    doctor_a, doctor_b = await _resource(api, tenant_a), await _resource(api, tenant_a)
    missing = await _post(api, tenant_a, _blocks(doctor_a), MON)
    assert missing.status_code == 422  # a person's block must name its location
    assert (
        await _post(api, tenant_a, _blocks(doctor_a), {**MON, "location_id": location})
    ).status_code == 201
    clash = await _post(api, tenant_a, _blocks(doctor_b), {**MON, "location_id": location})
    assert clash.json()["code"] == "location_conflict"
    table = await _resource(api, tenant_a, kind="asset")
    assert (await _post(api, tenant_a, _blocks(table), MON)).status_code == 201


async def test_T_P2_10_fixed_mode_refuses_a_block_location(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    resource = await _resource(api, tenant_a)
    response = await _post(
        api, tenant_a, _blocks(resource), {**MON, "location_id": await _location(api, tenant_a)}
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {**MON, "weekday": 0},
        {**MON, "weekday": 8},
        {**MON, "start": "12:00", "end": "09:00"},
        {**MON, "start": "09:00", "end": "09:00"},
        {**MON, "end": "24:30"},
        {**MON, "start": "9am"},
        {**MON, "valid_to": "2026-02-01"},
    ],
)
async def test_T_P2_10_invalid_blocks_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    resource = await _resource(api, tenant_a)
    assert (await _post(api, tenant_a, _blocks(resource), body)).status_code == 422


async def test_T_P2_10_delete_block_and_tenant_isolation(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    resource = await _resource(api, tenant_a)
    block = (await _post(api, tenant_a, _blocks(resource), MON)).json()
    assert (
        await api.delete(f"/v1/schedule-blocks/{block['id']}", headers=tenant_b.headers())
    ).status_code == 404
    assert (await _post(api, tenant_b, _blocks(resource), MON)).status_code == 404
    assert (
        await api.delete(f"/v1/schedule-blocks/{block['id']}", headers=tenant_a.headers())
    ).status_code == 204
    assert (
        await _post(api, tenant_a, _blocks(resource), MON)
    ).status_code == 201  # slot free again


# --- T-P2-11 -------------------------------------------------------------------------------

T10 = datetime(2026, 3, 10, 10, 0, tzinfo=UTC)


async def _appointments(tenant: ApiTenant, resource: str) -> dict[str, uuid.UUID]:
    conn, company = tenant.conn, tenant.company_id
    service = await factories.create_service(conn, company)
    client = await factories.create_client(conn, company)
    r = uuid.UUID(resource)
    m30 = timedelta(minutes=30)
    made = {
        "booked": await factories.insert_appointment(
            conn, company, service, r, client, T10, T10 + m30
        ),
        "confirmed": await factories.insert_appointment(
            conn, company, service, r, client, T10 + m30, T10 + 2 * m30, "confirmed"
        ),
        "cancelled": await factories.insert_appointment(
            conn,
            company,
            service,
            r,
            client,
            T10,
            T10 + m30,
            "cancelled",
            cancel_reason="client_request",
        ),
        "before": await factories.insert_appointment(
            conn, company, service, r, client, T10 - m30, T10
        ),
    }
    return made


async def test_T_P2_11_closed_exception_returns_affected_appointments(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    resource = await _resource(api, tenant_a)
    other = await _resource(api, tenant_a)
    made = await _appointments(tenant_a, resource)
    body = {
        "resource_id": resource,
        "kind": "closed",
        "start": T10.isoformat(),
        "end": (T10 + timedelta(hours=2)).isoformat(),
        "reason": "Doctor ill",
    }
    response = await _post(api, tenant_a, "/v1/schedule-exceptions", body)
    assert response.status_code == 201, response.text
    exception = response.json()
    affected = {a["id"]: a for a in exception["affected_appointments"]}
    assert set(affected) == {str(made["booked"]), str(made["confirmed"])}
    assert affected[str(made["booked"])]["status"] == "booked"
    assert affected[str(made["booked"])]["reference_code"].startswith("APT-")
    assert exception["reason"] == "Doctor ill"

    on_other = await _post(api, tenant_a, "/v1/schedule-exceptions", {**body, "resource_id": other})
    assert on_other.json()["affected_appointments"] == []


async def test_T_P2_11_company_wide_closure_covers_every_resource(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    resource = await _resource(api, tenant_a)
    made = await _appointments(tenant_a, resource)
    body = {
        "kind": "closed",
        "start": T10.isoformat(),
        "end": (T10 + timedelta(minutes=1)).isoformat(),
    }
    response = await _post(api, tenant_a, "/v1/schedule-exceptions", body)
    assert [a["id"] for a in response.json()["affected_appointments"]] == [str(made["booked"])]
    assert response.json()["resource_id"] is None


async def test_T_P2_11_extra_opening_affects_nothing_and_staff_may_manage(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    resource = await _resource(api, tenant_a)
    await _appointments(tenant_a, resource)
    staff = tenant_a.headers(("staff",), sub=await tenant_a.add_user(("staff",)))
    body = {
        "resource_id": resource,
        "kind": "extra_open",
        "start": T10.isoformat(),
        "end": (T10 + timedelta(hours=1)).isoformat(),
    }
    created = await api.post("/v1/schedule-exceptions", headers=staff, json=body)
    assert created.status_code == 201, created.text
    assert created.json()["affected_appointments"] == []
    listing = await api.get(
        "/v1/schedule-exceptions", headers=staff, params={"resource_id": resource}
    )
    assert [e["id"] for e in listing.json()["items"]] == [created.json()["id"]]
    deleted = await api.delete(f"/v1/schedule-exceptions/{created.json()['id']}", headers=staff)
    assert deleted.status_code == 204


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "closed", "start": "2026-03-10T10:00:00Z", "end": "2026-03-10T09:00:00Z"},
        {"kind": "closed", "start": "2026-03-10T10:00:00", "end": "2026-03-10T11:00:00"},
        {"kind": "holiday", "start": "2026-03-10T10:00:00Z", "end": "2026-03-10T11:00:00Z"},
        {
            "kind": "closed",
            "start": "2026-03-10T10:00:00Z",
            "end": "2026-03-10T11:00:00Z",
            "resource_id": str(uuid.uuid4()),
        },
    ],
)
async def test_T_P2_11_invalid_exceptions_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    assert (await _post(api, tenant_a, "/v1/schedule-exceptions", body)).status_code == 422


# --- T-P2-12 -------------------------------------------------------------------------------

RULE = {"room_type": "double", "date_from": "2026-07-01", "date_to": "2026-08-31", "min_nights": 3}


async def test_T_P2_12_overlapping_stay_rule_is_409(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    created = await _post(api, tenant_a, "/v1/stay-rules", RULE)
    assert created.status_code == 201, created.text
    assert created.json()["date_to"] == "2026-08-31"
    clash = await _post(
        api,
        tenant_a,
        "/v1/stay-rules",
        {**RULE, "date_from": "2026-08-31", "date_to": "2026-09-15"},
    )
    assert clash.status_code == 409
    assert clash.json()["code"] == "stay_rule_overlap"
    next_day = await _post(
        api,
        tenant_a,
        "/v1/stay-rules",
        {**RULE, "date_from": "2026-09-01", "date_to": "2026-09-15"},
    )
    assert next_day.status_code == 201
    assert (
        await _post(api, tenant_a, "/v1/stay-rules", {**RULE, "room_type": "single"})
    ).status_code == 201
    assert (await _post(api, tenant_b, "/v1/stay-rules", RULE)).status_code == 201  # other company


async def test_T_P2_12_list_and_delete(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    rule = (
        await _post(api, tenant_a, "/v1/stay-rules", {**RULE, "closed_to_arrival": True})
    ).json()
    listing = (
        await api.get("/v1/stay-rules", headers=tenant_a.headers(), params={"room_type": "double"})
    ).json()
    assert [r["id"] for r in listing["items"]] == [rule["id"]]
    assert listing["items"][0]["closed_to_arrival"] is True
    assert (
        await api.delete(f"/v1/stay-rules/{rule['id']}", headers=tenant_a.headers())
    ).status_code == 204
    assert (await _post(api, tenant_a, "/v1/stay-rules", RULE)).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {**RULE, "min_nights": 5, "max_nights": 2},
        {**RULE, "min_advance_days": 10, "max_advance_days": 1},
        {**RULE, "date_to": "2026-06-01"},
        {**RULE, "min_nights": 0},
        {**RULE, "room_type": ""},
    ],
)
async def test_T_P2_12_invalid_stay_rules_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    assert (await _post(api, tenant_a, "/v1/stay-rules", body)).status_code == 422
