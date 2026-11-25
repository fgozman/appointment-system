"""Admin catalogue (SPEC 10.2): services (T-P2-08), resources (T-P2-09), categories,
locations, service resources and FAQ entries."""

import uuid
from typing import Any

import httpx
import pytest

from tests.api.conftest import ApiTenant, bearer

INTERVAL = {"name": "ORL consultation", "slot_type": "interval", "duration_minutes": 20}
NIGHTS = {
    "name": "Double room",
    "slot_type": "night_range",
    "check_in_time": "14:00",
    "check_out_time": "11:00",
}


async def _post(api: httpx.AsyncClient, tenant: ApiTenant, path: str, body: Any) -> httpx.Response:
    return await api.post(path, headers=tenant.headers(), json=body)


# --- T-P2-08: services ---------------------------------------------------------------------


@pytest.mark.parametrize("body", [INTERVAL, NIGHTS])
async def test_T_P2_08_valid_services_are_created(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    response = await _post(api, tenant_a, "/v1/services", body)
    assert response.status_code == 201, response.text
    service = response.json()
    assert service["slot_type"] == body["slot_type"]
    assert service["active"] is True
    assert service["hold_minutes"] is None  # no override: company default applies


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({**INTERVAL, "duration_minutes": None}, id="interval-without-duration"),
        pytest.param({"name": "x", "slot_type": "interval"}, id="interval-duration-missing"),
        pytest.param({**INTERVAL, "duration_minutes": 0}, id="duration-0"),
        pytest.param({**NIGHTS, "check_in_time": None}, id="night-without-check-in"),
        pytest.param({**NIGHTS, "check_out_time": None}, id="night-without-check-out"),
        pytest.param({**INTERVAL, "fee_amount": "50.00"}, id="fee-amount-only"),
        pytest.param({**INTERVAL, "fee_currency": "RON"}, id="fee-currency-only"),
        pytest.param(
            {**INTERVAL, "fee_amount": "50", "fee_currency": "RON"}, id="fee-kind-missing"
        ),
        pytest.param(
            {**INTERVAL, "fee_amount": "-1", "fee_currency": "RON", "fee_kind": "price"},
            id="fee-negative",
        ),
        pytest.param(
            {**INTERVAL, "fee_amount": "1", "fee_currency": "ron", "fee_kind": "price"},
            id="currency-format",
        ),
        pytest.param({**INTERVAL, "buffer_minutes": -5}, id="buffer-negative"),
        pytest.param({**INTERVAL, "hold_minutes": 0}, id="override-invalid"),
        pytest.param({**INTERVAL, "slot_type": "daily"}, id="slot-type"),
        pytest.param(
            {**INTERVAL, "required_fields": [{"key": "Bad Key", "label": "x", "type": "text"}]},
            id="field-key",
        ),
        pytest.param({**INTERVAL, "category_id": str(uuid.uuid4())}, id="unknown-category"),
    ],
)
async def test_T_P2_08_service_rules_are_enforced(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    response = await _post(api, tenant_a, "/v1/services", body)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_request"


async def test_T_P2_08_fee_amount_currency_and_kind_together(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    body = {**INTERVAL, "fee_amount": "150.00", "fee_currency": "RON", "fee_kind": "price"}
    service = (await _post(api, tenant_a, "/v1/services", body)).json()
    assert (service["fee_amount"], service["fee_currency"], service["fee_kind"]) == (
        "150.00",
        "RON",
        "price",
    )


async def test_T_P2_08_patch_revalidates_the_whole_service(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    service = (await _post(api, tenant_a, "/v1/services", INTERVAL)).json()
    path = f"/v1/services/{service['id']}"
    bad = await api.patch(path, headers=tenant_a.headers(), json={"slot_type": "night_range"})
    assert bad.status_code == 422
    good = await api.patch(
        path,
        headers=tenant_a.headers(),
        json={"hold_minutes": 15, "deadline_policy": "auto_cancel", "sensitive": True},
    )
    assert good.status_code == 200, good.text
    assert (good.json()["hold_minutes"], good.json()["sensitive"]) == (15, True)
    cleared = await api.patch(path, headers=tenant_a.headers(), json={"hold_minutes": None})
    assert cleared.json()["hold_minutes"] is None  # back to the company default


async def test_T_P2_08_required_fields_and_category(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    category = (await _post(api, tenant_a, "/v1/service-categories", {"name": "Clinic"})).json()
    fields = [
        {"key": "date_of_birth", "label": "Date of birth", "type": "date", "sensitive": True},
        {"key": "notes", "label": "Notes", "type": "text"},
    ]
    body = {**INTERVAL, "category_id": category["id"], "required_fields": fields}
    service = (await _post(api, tenant_a, "/v1/services", body)).json()
    assert service["category_id"] == category["id"]
    assert service["required_fields"][0]["sensitive"] is True
    assert service["required_fields"][1]["sensitive"] is False


async def test_T_P2_08_delete_deactivates_and_lists_filter(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    service = (await _post(api, tenant_a, "/v1/services", INTERVAL)).json()
    assert (
        await api.delete(f"/v1/services/{service['id']}", headers=tenant_a.headers())
    ).status_code == 204
    read = await api.get(f"/v1/services/{service['id']}", headers=tenant_a.headers())
    assert read.json()["active"] is False
    listing = (await api.get("/v1/services", headers=tenant_a.headers())).json()["items"]
    assert [s["id"] for s in listing] == [service["id"]]
    active = await api.get("/v1/services", headers=tenant_a.headers(), params={"active": "true"})
    assert active.json()["items"] == []


async def test_T_P2_08_booking_keys_read_services_but_cannot_write(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    service = (await _post(api, tenant_a, "/v1/services", INTERVAL)).json()
    key = bearer(await tenant_a.api_key(("booking",)))
    assert (await api.get("/v1/services", headers=key)).status_code == 200
    assert (
        await api.get(f"/v1/services/{service['id']}/resources", headers=key)
    ).status_code == 200
    denied = await api.post("/v1/services", headers=key, json=INTERVAL)
    assert denied.json()["code"] == "insufficient_scope"


# --- T-P2-09: resources --------------------------------------------------------------------


async def test_T_P2_09_resource_crud(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    location = (
        await _post(api, tenant_a, "/v1/locations", {"name": "Cabinet 3", "address": "Str. A 1"})
    ).json()
    created = await _post(
        api,
        tenant_a,
        "/v1/resources",
        {"kind": "person", "name": "Dr. Ionescu", "default_location_id": location["id"]},
    )
    assert created.status_code == 201, created.text
    resource = created.json()
    assert resource["capacity"] == 1
    path = f"/v1/resources/{resource['id']}"

    staff = await tenant_a.add_user(("staff",))
    read = await api.get(path, headers=tenant_a.headers(("staff",), sub=staff))
    assert read.json()["name"] == "Dr. Ionescu"

    patched = await api.patch(
        path, headers=tenant_a.headers(), json={"name": "Dr. A. Ionescu", "capacity": 2}
    )
    assert (patched.json()["name"], patched.json()["capacity"]) == ("Dr. A. Ionescu", 2)
    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 204
    assert (await api.get(path, headers=tenant_a.headers())).json()["active"] is False


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "asset", "name": "Table 1", "capacity": 0},
        {"kind": "asset", "name": "Table 1", "seats": 0},
        {"kind": "robot", "name": "R2"},
        {"kind": "asset", "name": ""},
        {"kind": "asset", "name": "T", "default_location_id": str(uuid.uuid4())},
    ],
)
async def test_T_P2_09_invalid_resources_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    assert (await _post(api, tenant_a, "/v1/resources", body)).status_code == 422


async def test_T_P2_09_capacity_patch_below_1_is_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    resource = (
        await _post(api, tenant_a, "/v1/resources", {"kind": "asset", "name": "Desk"})
    ).json()
    response = await api.patch(
        f"/v1/resources/{resource['id']}", headers=tenant_a.headers(), json={"capacity": 0}
    )
    assert response.status_code == 422


async def test_T_P2_09_other_companys_resource_is_404(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    resource = (
        await _post(api, tenant_b, "/v1/resources", {"kind": "asset", "name": "Desk"})
    ).json()
    for method in ("GET", "PATCH", "DELETE"):
        response = await api.request(
            method,
            f"/v1/resources/{resource['id']}",
            headers=tenant_a.headers(),
            json={"name": "x"},
        )
        assert response.status_code == 404, method


# --- service resources, categories, locations, FAQ -----------------------------------------


async def test_service_resources_put_replaces_the_set(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    service = (await _post(api, tenant_a, "/v1/services", INTERVAL)).json()
    r1 = (await _post(api, tenant_a, "/v1/resources", {"kind": "person", "name": "Dr. A"})).json()
    r2 = (await _post(api, tenant_a, "/v1/resources", {"kind": "person", "name": "Dr. B"})).json()
    path = f"/v1/services/{service['id']}/resources"
    put = await api.put(
        path, headers=tenant_a.headers(), json={"resource_ids": [r1["id"], r2["id"]]}
    )
    assert put.status_code == 200, put.text
    assert {r["id"] for r in put.json()["items"]} == {r1["id"], r2["id"]}
    put = await api.put(path, headers=tenant_a.headers(), json={"resource_ids": [r2["id"]]})
    assert [r["id"] for r in put.json()["items"]] == [r2["id"]]

    foreign = (
        await _post(api, tenant_b, "/v1/resources", {"kind": "person", "name": "Dr. X"})
    ).json()
    bad = await api.put(path, headers=tenant_a.headers(), json={"resource_ids": [foreign["id"]]})
    assert bad.status_code == 422
    assert (await api.get(path, headers=tenant_a.headers())).json()["items"][0]["id"] == r2["id"]


async def test_service_categories_patch_and_delete(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    category = (await _post(api, tenant_a, "/v1/service-categories", {"name": "A"})).json()
    service = (
        await _post(api, tenant_a, "/v1/services", {**INTERVAL, "category_id": category["id"]})
    ).json()
    path = f"/v1/service-categories/{category['id']}"
    patched = await api.patch(path, headers=tenant_a.headers(), json={"name": "B", "sort_order": 3})
    assert (patched.json()["name"], patched.json()["sort_order"]) == ("B", 3)
    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 204
    after = (await api.get(f"/v1/services/{service['id']}", headers=tenant_a.headers())).json()
    assert after["category_id"] is None  # the service stays, uncategorised
    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 404


async def test_locations_crud_and_in_use(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    location = (await _post(api, tenant_a, "/v1/locations", {"name": "Cabinet 1"})).json()
    path = f"/v1/locations/{location['id']}"
    patched = await api.patch(path, headers=tenant_a.headers(), json={"address": "Str. B 2"})
    assert patched.json()["address"] == "Str. B 2"
    listing = (await api.get("/v1/locations", headers=tenant_a.headers())).json()
    assert [loc["name"] for loc in listing["items"]] == ["Cabinet 1"]
    await _post(
        api,
        tenant_a,
        "/v1/resources",
        {"kind": "person", "name": "Dr", "default_location_id": location["id"]},
    )
    in_use = await api.delete(path, headers=tenant_a.headers())
    assert in_use.status_code == 409
    assert in_use.json()["code"] == "in_use"
    unused = (await _post(api, tenant_a, "/v1/locations", {"name": "Spare"})).json()
    assert (
        await api.delete(f"/v1/locations/{unused['id']}", headers=tenant_a.headers())
    ).status_code == 204


async def test_faq_entries_crud(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    entry = await _post(
        api,
        tenant_a,
        "/v1/faq-entries",
        {"question": "Parking?", "answer": "Yes, free.", "language": "en"},
    )
    assert entry.status_code == 201, entry.text
    path = f"/v1/faq-entries/{entry.json()['id']}"
    patched = await api.patch(
        path, headers=tenant_a.headers(), json={"answer": "Yes, 2 hours free."}
    )
    assert patched.json()["answer"] == "Yes, 2 hours free."
    listing = await api.get(
        "/v1/faq-entries", headers=tenant_a.headers(), params={"language": "en"}
    )
    assert len(listing.json()["items"]) == 1
    assert (await api.delete(path, headers=tenant_a.headers())).status_code == 204
    bad = await _post(
        api, tenant_a, "/v1/faq-entries", {"question": "", "answer": "x", "language": "en"}
    )
    assert bad.status_code == 422
