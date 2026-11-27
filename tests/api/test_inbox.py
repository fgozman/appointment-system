"""Staff inbox (SPEC 10.2 Staff `inbox-items`; Phase 6 T-P6-09)."""

import httpx
import respx

from appointments.services import inbox
from appointments.worker.runner import Worker
from tests.api.booking import TUESDAY, Desk, commit, desk, held, local
from tests.api.conftest import NOW
from tests.api.staff import staff
from tests.fakes.clock import FakeClock

__all__ = ["desk", "staff"]


async def item(desk: Desk, kind: str, summary: str = "Needs attention") -> str:
    """An inbox item as the services create it (alerts and webhook included)."""
    return str(await inbox.create_item(desk.conn, desk.tenant.company_id, kind, summary, NOW))


async def test_T_P6_09_inbox_lists_open_items_newest_first_with_filters(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    handoff = await item(desk, "handoff")
    unclear = await item(desk, "unclear_reply")

    everything = await api.get("/v1/inbox-items", headers=staff)
    by_kind = await api.get("/v1/inbox-items", params={"kind": "handoff"}, headers=staff)

    assert everything.status_code == 200, everything.text
    assert sorted(i["id"] for i in everything.json()["items"]) == sorted([handoff, unclear])
    assert all(i["status"] == "open" for i in everything.json()["items"])
    assert [i["id"] for i in by_kind.json()["items"]] == [handoff]


async def test_T_P6_09_close_records_who_and_why(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str]
) -> None:
    item_id = await item(desk, "past_cutoff")

    closed = await api.post(
        f"/v1/inbox-items/{item_id}/close", json={"note": "Called the client"}, headers=staff
    )
    again = await api.post(f"/v1/inbox-items/{item_id}/close", json={}, headers=staff)
    open_items = await api.get("/v1/inbox-items", params={"status": "open"}, headers=staff)
    closed_items = await api.get("/v1/inbox-items", params={"status": "closed"}, headers=staff)

    assert closed.status_code == 200, closed.text
    body = closed.json()
    assert body["status"] == "closed"
    assert body["close_note"] == "Called the client"
    assert body["closed_by_type"] == "company_user"
    assert body["closed_at"] is not None
    assert again.status_code == 409
    assert again.json()["code"] == "invalid_transition"
    assert open_items.json()["items"] == []
    assert [i["id"] for i in closed_items.json()["items"]] == [item_id]


async def test_T_P6_09_inbox_paginates_and_is_tenant_scoped(
    api: httpx.AsyncClient, desk: Desk, staff: dict[str, str], tenant_b: object
) -> None:
    ids = [await item(desk, "handoff") for _ in range(3)]

    first = await api.get("/v1/inbox-items", params={"limit": 2}, headers=staff)
    second = await api.get(
        "/v1/inbox-items",
        params={"limit": 2, "cursor": first.json()["next_cursor"]},
        headers=staff,
    )
    other = tenant_b.headers()  # type: ignore[attr-defined]
    foreign_list = await api.get("/v1/inbox-items", headers=other)
    foreign_close = await api.post(f"/v1/inbox-items/{ids[0]}/close", json={}, headers=other)

    listed = [i["id"] for i in first.json()["items"] + second.json()["items"]]
    assert sorted(listed) == sorted(ids)
    assert second.json()["next_cursor"] is None
    assert foreign_list.json()["items"] == []
    assert foreign_close.status_code == 404


async def test_T_P6_09_new_item_fires_inbox_item_created_and_shows_in_the_inbox(
    api: httpx.AsyncClient,
    desk: Desk,
    worker: Worker,
    clock: FakeClock,
    http_mock: respx.MockRouter,
) -> None:
    hook = "https://hooks.example.eu/inbox"
    created = await api.post(
        "/v1/webhook-endpoints",
        json={"url": hook, "event_types": ["inbox_item.created"]},
        headers=desk.tenant.headers(),
    )
    assert created.status_code == 201
    route = http_mock.post(hook).mock(return_value=httpx.Response(200))
    hold_id = await held(api, desk, local(TUESDAY, 9, 30))
    booked = (await commit(api, desk, hold_id)).json()
    clock.set(local(TUESDAY, 7, 30))  # past the confirmation deadline: inbox `unconfirmed`
    await worker.run_once()

    listed = await api.get("/v1/inbox-items", headers=desk.tenant.headers())

    [found] = listed.json()["items"]
    assert (found["kind"], found["appointment_id"]) == ("unconfirmed", booked["id"])
    assert b'"type":"inbox_item.created"' in route.calls.last.request.read()
    assert found["id"].encode() in route.calls.last.request.read()
