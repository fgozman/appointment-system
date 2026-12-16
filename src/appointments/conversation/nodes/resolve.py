"""`resolve_and_match` (SPEC 12.1): code turns the understanding into booking facts: the
service (fuzzy, then `match_service_fallback`), the resource of that service, the date
range in the company time zone, party size and known non-sensitive booking fields."""

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from appointments.conversation.dates import resolve_wanted
from appointments.conversation.deps import Deps
from appointments.conversation.matching import Named, fuzzy_match
from appointments.conversation.nodes.match import match_service
from appointments.conversation.state import State
from appointments.services import company_settings
from appointments.services.availability import service_context, service_resources


async def resolve_and_match(state: State, deps: Deps) -> dict[str, Any]:
    understanding = state.get("understanding")
    if not understanding:
        return {}
    update: dict[str, Any] = {}
    company_id = uuid.UUID(state["company_id"])
    if understanding.get("service_text"):
        services = [Named(uuid.UUID(s["id"]), s["name"]) for s in state.get("services", [])]
        found = await match_service(
            understanding["service_text"], services, company_id, deps.models_for(state)
        )
        update["service_unmatched"] = not found
        if len(found) == 1:
            if str(found[0].id) != state.get("service_id"):
                update |= {
                    "service_id": str(found[0].id),
                    "resource_id": None,
                    "resource_chosen": False,
                    "booking_data": {},
                }
            update["service_candidates"] = []
        else:
            update["service_candidates"] = [str(s.id) for s in found]
    if understanding.get("party_size"):
        update["party_size"] = understanding["party_size"]
    async with deps.tenant(state) as conn:
        tz = ZoneInfo((await company_settings.get_settings(conn))["time_zone"])
        current = state.get("range_from")
        wanted = resolve_wanted(
            understanding.get("date_phrase"),
            understanding.get("part_of_day"),
            understanding.get("time"),
            deps.clock.now(),
            tz,
            day=datetime.fromisoformat(current).astimezone(tz).date() if current else None,
            listed=_listed(state),
        )
        if wanted is not None:
            update["range_from"] = wanted.start.isoformat()
            update["range_to"] = wanted.end.isoformat()
            update["wanted_start"] = wanted.at and wanted.at.isoformat()
        service_id = update.get("service_id", state.get("service_id"))
        if service_id:
            ctx = await service_context(conn, uuid.UUID(service_id))
            update |= _fields(ctx.service["required_fields"], understanding, state, update)
            if understanding.get("resource_text"):
                update |= await _resource(conn, uuid.UUID(service_id), understanding)
    return update


def _listed(state: State) -> list[datetime]:
    """The starts of the slots the pending question lists (none unless it lists slots)."""
    if state.get("step") != "choose_slot":
        return []
    options = state.get("slot_options") or {}
    return [datetime.fromisoformat(o["start"]) for o in options.values()]


def _fields(
    required: list[dict[str, Any]],
    understanding: dict[str, Any],
    state: State,
    update: dict[str, Any],
) -> dict[str, Any]:
    """Only keys the service asks for, and never sensitive ones (those are asked directly)."""
    allowed = {f["key"] for f in required if not f.get("sensitive")}
    given = {k: v for k, v in understanding.get("booking_fields", {}).items() if k in allowed}
    if not given:
        return {}
    return {
        "booking_data": {**update.get("booking_data", state.get("booking_data") or {}), **given}
    }


async def _resource(
    conn: Any, service_id: uuid.UUID, understanding: dict[str, Any]
) -> dict[str, Any]:
    resources = [Named(r["id"], r["name"]) for r in await service_resources(conn, service_id)]
    found = fuzzy_match(understanding["resource_text"], resources)
    if len(found) != 1:
        return {}
    return {"resource_id": str(found[0].id), "resource_chosen": True}
