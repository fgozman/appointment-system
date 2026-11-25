"""Pure booking rules (BR-03, BR-04, BR-08, BR-15 at booking time)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from appointments.domain.slots import Slot

COUNTED_STATUSES = ("booked", "confirmed")  # BR-08: holds do not count


def nearest(slots: Sequence[Slot], target: datetime, count: int) -> list[Slot]:
    """Alternatives to a taken slot: closest start first, then earlier, then by name."""
    return sorted(
        slots, key=lambda s: (abs(s.start - target), s.start, s.resource_name, s.resource_id)
    )[:count]


def in_booking_window(
    start: datetime, now: datetime, min_lead_minutes: int, max_horizon_days: int
) -> bool:
    """BR-03, as the availability engine applies it: inclusive at both ends."""
    earliest = now + timedelta(minutes=min_lead_minutes)
    return earliest <= start <= now + timedelta(days=max_horizon_days)


def missing_fields(required: Sequence[Mapping[str, Any]], data: Mapping[str, Any]) -> list[str]:
    """Keys of the service's `required_fields` that are absent, null or blank, in order."""

    def present(value: Any) -> bool:
        return value is not None and not (isinstance(value, str) and not value.strip())

    return [f["key"] for f in required if not present(data.get(f["key"]))]


@dataclass(frozen=True)
class Restriction:
    """BR-15 action in force for a client (`clients.restriction`; computed in Phase 6)."""

    action: str  # "block" or "limit_active"
    limit: int | None = None


def active_restriction(
    restriction: Mapping[str, Any] | None, restricted_until: datetime | None, now: datetime
) -> Restriction | None:
    """In force while `restricted_until` is unset or still ahead; `warn` restricts nothing."""
    if not restriction or restriction.get("action") not in ("block", "limit_active"):
        return None
    if restricted_until is not None and restricted_until <= now:
        return None
    return Restriction(restriction["action"], restriction.get("limit"))


def client_limit(policy_limit: int, restriction: Restriction | None) -> int:
    """BR-08 limit, lowered by a `limit_active` restriction (BR-15)."""
    if restriction is not None and restriction.action == "limit_active" and restriction.limit:
        return min(policy_limit, restriction.limit)
    return policy_limit


def before_cutoff(start: datetime, now: datetime, cutoff_minutes: int) -> bool:
    """BR-11: clients may cancel or reschedule until the cutoff, inclusive."""
    return now <= start - timedelta(minutes=cutoff_minutes)
