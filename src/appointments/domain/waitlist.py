"""Waitlist rules (SPEC 5.3, BR-16, Flow D): state tables, matching, priority, offer modes,
offer windows and the daily offer cap. Pure: no I/O, no clock."""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from appointments.domain.appointment_states import InvalidTransitionError
from appointments.domain.slots import fits

ENTRY_TRANSITIONS: dict[str, frozenset[str]] = {
    "waiting": frozenset({"offered", "withdrawn", "expired"}),
    "offered": frozenset({"fulfilled", "waiting", "withdrawn", "expired"}),
}
OFFER_TRANSITIONS: dict[str, frozenset[str]] = {
    "open": frozenset({"accepted", "declined", "expired", "taken"}),
}
ACTIVE_ENTRY_STATUSES = ("waiting", "offered")  # count towards `max_waitlist_per_client`


def _checked(table: dict[str, frozenset[str]], current: str, target: str) -> str:
    if target not in table.get(current, frozenset()):
        raise InvalidTransitionError(current, target)
    return target


def entry_transition(current: str, target: str) -> str:
    return _checked(ENTRY_TRANSITIONS, current, target)


def offer_transition(current: str, target: str) -> str:
    return _checked(OFFER_TRANSITIONS, current, target)


# --- Matching (Flow D 2) --------------------------------------------------------------------


@dataclass(frozen=True)
class PreferredTime:
    """Company wall time `[start, end)` on `weekdays` (1 = Monday; None = every day);
    `end` None means midnight (24:00)."""

    weekdays: tuple[int, ...] | None
    start: time
    end: time | None

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> "PreferredTime":
        end = value["end"]
        return cls(
            tuple(value["weekdays"]) if value.get("weekdays") else None,
            time.fromisoformat(value["start"]),
            None if end == "24:00" else time.fromisoformat(end),
        )

    def contains(self, local: datetime) -> bool:
        if self.weekdays is not None and local.isoweekday() not in self.weekdays:
            return False
        wall = local.time().replace(tzinfo=None)
        return self.start <= wall and (self.end is None or wall < self.end)


def matches_preferred_times(
    start: datetime, tz: ZoneInfo, preferred: Sequence[PreferredTime]
) -> bool:
    """No preferred times means any time."""
    local = start.astimezone(tz)
    return not preferred or any(p.contains(local) for p in preferred)


@dataclass(frozen=True)
class FreedSlot:
    """A slot that capacity freed: the released appointment's service, resource and
    period; `seats` of the resource (None: no limit)."""

    service_id: uuid.UUID
    resource_id: uuid.UUID
    start: datetime
    end: datetime
    seats: int | None


@dataclass(frozen=True)
class Candidate:
    id: uuid.UUID
    client_id: uuid.UUID
    service_id: uuid.UUID
    resource_id: uuid.UUID | None
    wanted_from: datetime
    wanted_to: datetime
    preferred_times: tuple[PreferredTime, ...]
    party_size: int | None
    joined_at: datetime

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Candidate":
        return cls(
            row["id"],
            row["client_id"],
            row["service_id"],
            row["resource_id"],
            row["wanted"].lower,
            row["wanted"].upper,
            tuple(PreferredTime.from_json(p) for p in row["preferred_times"]),
            row["party_size"],
            row["joined_at"],
        )


def matches(entry: Candidate, slot: FreedSlot, tz: ZoneInfo) -> bool:
    """Flow D 2: same service; the preferred resource if any; the slot starts in the
    wanted range `[from, to)` and at a preferred time; the party fits the seats."""
    return (
        entry.service_id == slot.service_id
        and entry.resource_id in (None, slot.resource_id)
        and entry.wanted_from <= slot.start < entry.wanted_to
        and matches_preferred_times(slot.start, tz, entry.preferred_times)
        and fits(slot.seats, entry.party_size)
    )


def in_priority_order(entries: Sequence[Candidate], priority: str) -> list[Candidate]:
    """`longest_waiting`: earliest joined first; `most_recent`: latest joined first."""
    return sorted(entries, key=lambda e: (e.joined_at, e.id), reverse=priority == "most_recent")


def offers_per_round(mode: str, batch_size: int, available: int) -> int:
    """`sequential` 1, `batch` up to `batch_size`, `broadcast` every available entry."""
    wanted = {"sequential": 1, "batch": batch_size}.get(mode, available)
    return min(wanted, available)


def offer_expiry(send_at: datetime, slot_start: datetime, policy: Mapping[str, Any]) -> datetime:
    """The near window when the slot starts within `near_threshold_hours` of sending,
    else the far one; never after the slot start."""
    near = slot_start - send_at <= timedelta(hours=policy["near_threshold_hours"])
    minutes = policy["offer_window_near_minutes" if near else "offer_window_far_minutes"]
    return min(send_at + timedelta(minutes=minutes), slot_start)


def local_day(moment: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """`[start, end)` in UTC of the company-local calendar day containing `moment`
    (`max_offers_per_entry_per_day`)."""
    day = moment.astimezone(tz).date()
    return _midnight(day, tz), _midnight(day + timedelta(days=1), tz)


def _midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=tz).astimezone(UTC)
