"""Availability engine (SPEC BR-01..BR-06, BR-17): pure slot and stay computation, no I/O.

Times are timezone-aware; weekly blocks are wall-clock times in the company time zone.
"""

import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

ONE_DAY = timedelta(days=1)
NoneReason = Literal["no_capacity", "outside_booking_window", "no_resources"]
PartOfDay = Literal["morning", "afternoon", "evening"]


@dataclass(frozen=True)
class WeeklyBlock:
    weekday: int  # 1 = Monday ... 7 = Sunday
    start_minute: int
    end_minute: int  # may be 1440 (24:00)
    valid_from: date
    valid_to: date | None  # inclusive; None = open-ended
    location_id: uuid.UUID | None


@dataclass(frozen=True)
class Busy:
    """An appointment occupying the resource, as stored (any status)."""

    start: datetime
    end: datetime
    status: str
    hold_expires_at: datetime | None = None


@dataclass(frozen=True)
class ResourceSchedule:
    resource_id: uuid.UUID
    name: str
    capacity: int
    seats: int | None
    default_location_id: uuid.UUID | None
    blocks: tuple[WeeklyBlock, ...]
    closures: tuple[tuple[datetime, datetime], ...]
    extra_openings: tuple[tuple[datetime, datetime], ...]
    busy: tuple[Busy, ...]


@dataclass(frozen=True)
class SlotRequest:
    now: datetime
    time_zone: ZoneInfo
    duration_minutes: int
    buffer_minutes: int
    min_lead_minutes: int
    max_horizon_days: int
    window_from: datetime | None
    window_to: datetime | None  # exclusive, on the slot start
    part_of_day: PartOfDay | None
    party_size: int | None
    limit: int


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime
    resource_id: uuid.UUID
    resource_name: str
    location_id: uuid.UUID | None


@dataclass(frozen=True)
class SlotResult:
    slots: list[Slot]
    none_reason: NoneReason | None


ACTIVE_STATUSES = frozenset({"held", "booked", "confirmed"})
Interval = tuple[datetime, datetime]


def is_active(busy: Busy, now: datetime) -> bool:
    """Occupies capacity (BR-01); a hold past its expiry is as good as released (BR-04)."""
    if busy.status not in ACTIVE_STATUSES:
        return False
    return busy.status != "held" or busy.hold_expires_at is None or busy.hold_expires_at > now


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


class Occupancy:
    """Active appointments of one resource, indexed by start for fast overlap counts."""

    def __init__(self, capacity: int, busy: Sequence[Busy], now: datetime) -> None:
        active = sorted((b.start, b.end) for b in busy if is_active(b, now))
        self._capacity = capacity
        self._starts = [start for start, _ in active]
        self._periods = active
        self._longest = max((e - s for s, e in active), default=timedelta(0))

    def has_room(self, start: datetime, end: datetime) -> bool:
        """BR-02: fewer overlapping active appointments than capacity (as the trigger
        counts). Only appointments starting in (start - longest, end) can overlap."""
        first = bisect_right(self._starts, start - self._longest)
        last = bisect_left(self._starts, end)
        taken = sum(1 for s, e in self._periods[first:last] if overlaps(start, end, s, e))
        return taken < self._capacity


def part_of_day(local_start: datetime) -> PartOfDay:
    """By local start time: morning < 12:00 <= afternoon < 17:00 <= evening."""
    if local_start.hour < 12:
        return "morning"
    return "afternoon" if local_start.hour < 17 else "evening"


def fits(seats: int | None, party_size: int | None) -> bool:
    """BR-02: tables (and rooms) need enough seats; no seats means no limit."""
    return party_size is None or seats is None or party_size <= seats


def booking_window(request: "SlotRequest | StayRequest") -> Interval:
    """BR-03: a slot (or stay) starts in [now + min_lead, now + max_horizon], inclusive."""
    return (
        request.now + timedelta(minutes=request.min_lead_minutes),
        request.now + timedelta(days=request.max_horizon_days),
    )


def _outside_window(request: SlotRequest) -> bool:
    earliest, latest = booking_window(request)
    if request.window_to is not None and request.window_to <= earliest:
        return True
    return request.window_from is not None and request.window_from > latest


def find_slots(resources: Sequence[ResourceSchedule], request: SlotRequest) -> SlotResult:
    """BR-01..BR-05; `none_reason` precedence: no_resources, outside_booking_window,
    no_capacity."""
    candidates = [r for r in resources if fits(r.seats, request.party_size)]
    if not candidates:
        return SlotResult([], "no_resources")
    if _outside_window(request):
        return SlotResult([], "outside_booking_window")
    slots = [
        slot
        for r in candidates
        for slot in _resource_slots(r, request)
        if request.part_of_day is None
        or part_of_day(slot.start.astimezone(request.time_zone)) == request.part_of_day
    ]
    slots.sort(key=lambda s: (s.start, s.resource_name, s.resource_id))
    if not slots:
        return SlotResult([], "no_capacity")
    return SlotResult(slots[: request.limit], None)


def _resource_slots(resource: ResourceSchedule, request: SlotRequest) -> Iterator[Slot]:
    duration = timedelta(minutes=request.duration_minutes)
    step = duration + timedelta(minutes=request.buffer_minutes)
    occupancy = Occupancy(resource.capacity, resource.busy, request.now)
    for start, end, location_id in _openings(resource, request):
        moment = start
        while moment + duration <= end:
            slot_end = moment + duration
            if (
                _in_window(moment, request)
                and _open(resource, moment, slot_end)
                and occupancy.has_room(moment, slot_end)
            ):
                yield Slot(moment, slot_end, resource.resource_id, resource.name, location_id)
            moment += step


def _open(resource: ResourceSchedule, start: datetime, end: datetime) -> bool:
    """Extra openings win over closures (BR-01: blocks - closed + extra openings)."""
    if any(o_start <= start and end <= o_end for o_start, o_end in resource.extra_openings):
        return True
    return not any(overlaps(start, end, c_start, c_end) for c_start, c_end in resource.closures)


def _in_window(start: datetime, request: SlotRequest) -> bool:
    earliest, latest = booking_window(request)
    if start < earliest or start > latest:
        return False
    if request.window_from is not None and start < request.window_from:
        return False
    return request.window_to is None or start < request.window_to


def _openings(
    resource: ResourceSchedule, request: SlotRequest
) -> list[tuple[datetime, datetime, uuid.UUID | None]]:
    """Blocks and extra openings merged per location into continuous intervals; the slot
    grid starts at each merged interval's start."""
    pieces = [
        *_block_openings(resource, request),
        *(
            (s.astimezone(UTC), e.astimezone(UTC), resource.default_location_id)
            for s, e in resource.extra_openings
        ),
    ]
    pieces.sort(key=lambda p: (str(p[2]), p[0]))
    merged: list[tuple[datetime, datetime, uuid.UUID | None]] = []
    for start, end, location_id in pieces:
        if merged and merged[-1][2] == location_id and start <= merged[-1][1]:
            last = merged[-1]
            merged[-1] = (last[0], max(last[1], end), location_id)
        else:
            merged.append((start, end, location_id))
    return merged


def _block_openings(
    resource: ResourceSchedule, request: SlotRequest
) -> Iterator[tuple[datetime, datetime, uuid.UUID | None]]:
    tz = request.time_zone
    for day in _local_days(request):
        midnight = datetime(day.year, day.month, day.day, tzinfo=tz)
        for b in resource.blocks:
            if b.weekday != day.isoweekday() or day < b.valid_from:
                continue
            if b.valid_to is not None and day > b.valid_to:
                continue
            yield (
                _wall(midnight, b.start_minute),
                _wall(midnight, b.end_minute),
                b.location_id or resource.default_location_id,
            )


def _wall(midnight: datetime, minutes: int) -> datetime:
    """Wall-clock time `minutes` after local midnight, in UTC. Aware arithmetic within one
    ZoneInfo is wall-clock arithmetic, so the grid itself must be cut in UTC."""
    return (midnight + timedelta(minutes=minutes)).astimezone(UTC)


def _local_days(request: SlotRequest) -> Iterator[date]:
    tz = request.time_zone
    earliest, latest = booking_window(request)
    if request.window_from is not None:
        earliest = max(earliest, request.window_from)
    if request.window_to is not None:
        latest = min(latest, request.window_to)
    first = earliest.astimezone(tz).date() - ONE_DAY  # a block may start the evening before
    last = latest.astimezone(tz).date()
    day = first
    while day <= last:
        yield day
        day += ONE_DAY


# --- Hotel stays (BR-17) -------------------------------------------------------------------

StayRuleName = Literal[
    "min_nights",
    "max_nights",
    "closed_to_arrival",
    "closed_to_departure",
    "min_advance_days",
    "max_advance_days",
]


@dataclass(frozen=True)
class Room:
    resource_id: uuid.UUID
    name: str
    room_type: str | None
    seats: int | None
    capacity: int
    closures: tuple[Interval, ...]
    busy: tuple[Busy, ...]


@dataclass(frozen=True)
class StayRuleData:
    room_type: str
    date_from: date  # arrivals from ... to ... (inclusive)
    date_to: date
    min_nights: int | None
    max_nights: int | None
    closed_to_arrival: bool
    closed_to_departure: bool
    min_advance_days: int | None
    max_advance_days: int | None


@dataclass(frozen=True)
class StayRequest:
    now: datetime
    time_zone: ZoneInfo
    check_in: date
    check_out: date  # after check_in
    guests: int
    check_in_time: time
    check_out_time: time
    min_lead_minutes: int
    max_horizon_days: int


@dataclass(frozen=True)
class StayResult:
    rooms: list[Room]
    check_in_at: datetime
    check_out_at: datetime
    nights: int
    none_reason: NoneReason | None


@dataclass(frozen=True)
class StayViolation:
    room_type: str
    rule: StayRuleName


class StayRuleViolation(Exception):
    """Every room type that could host the guests is ruled out by its stay rules."""

    def __init__(self, violations: list[StayViolation]) -> None:
        super().__init__("stay_rule_violation")
        self.violations = violations


def _rule_on(rules: Sequence[StayRuleData], room_type: str, day: date) -> StayRuleData | None:
    return next(
        (r for r in rules if r.room_type == room_type and r.date_from <= day <= r.date_to), None
    )


def stay_violations(
    rules: Sequence[StayRuleData], room_type: str, request: StayRequest
) -> list[StayRuleName]:
    """The arrival date's rule decides everything except `closed_to_departure`, which the
    rule covering the departure date decides."""
    broken: list[StayRuleName] = []
    arrival = _rule_on(rules, room_type, request.check_in)
    if arrival is not None:
        nights = (request.check_out - request.check_in).days
        advance = (request.check_in - request.now.astimezone(request.time_zone).date()).days
        checks: list[tuple[StayRuleName, bool]] = [
            ("min_nights", arrival.min_nights is not None and nights < arrival.min_nights),
            ("max_nights", arrival.max_nights is not None and nights > arrival.max_nights),
            ("closed_to_arrival", arrival.closed_to_arrival),
            (
                "min_advance_days",
                arrival.min_advance_days is not None and advance < arrival.min_advance_days,
            ),
            (
                "max_advance_days",
                arrival.max_advance_days is not None and advance > arrival.max_advance_days,
            ),
        ]
        broken.extend(name for name, failed in checks if failed)
    departure = _rule_on(rules, room_type, request.check_out)
    if departure is not None and departure.closed_to_departure:
        broken.append("closed_to_departure")
    return broken


def find_stay(
    rooms: Sequence[Room], rules: Sequence[StayRuleData], request: StayRequest
) -> StayResult:
    """Rooms free for the whole stay (every night). Precedence: no_resources,
    outside_booking_window, stay rules (raise when every room type is ruled out),
    no_capacity."""
    tz = request.time_zone
    check_in_at = datetime.combine(request.check_in, request.check_in_time, tz).astimezone(UTC)
    check_out_at = datetime.combine(request.check_out, request.check_out_time, tz).astimezone(UTC)

    def result(found: list[Room], reason: NoneReason | None) -> StayResult:
        nights = (request.check_out - request.check_in).days
        return StayResult(found, check_in_at, check_out_at, nights, reason)

    candidates = [r for r in rooms if fits(r.seats, request.guests)]
    if not candidates:
        return result([], "no_resources")
    earliest, latest = booking_window(request)
    if not earliest <= check_in_at <= latest:
        return result([], "outside_booking_window")
    allowed, violations = _apply_stay_rules(candidates, rules, request)
    if not allowed:
        raise StayRuleViolation(violations)
    free = [r for r in allowed if _room_free(r, check_in_at, check_out_at, request.now)]
    free.sort(key=lambda r: (r.name, r.resource_id))
    return result(free, None if free else "no_capacity")


def _apply_stay_rules(
    rooms: list[Room], rules: Sequence[StayRuleData], request: StayRequest
) -> tuple[list[Room], list[StayViolation]]:
    by_type: dict[str, list[StayRuleName]] = {}
    for room_type in {r.room_type for r in rooms if r.room_type is not None}:
        by_type[room_type] = stay_violations(rules, room_type, request)
    allowed = [r for r in rooms if r.room_type is None or not by_type[r.room_type]]
    violations = [
        StayViolation(room_type, rule)
        for room_type, broken in sorted(by_type.items())
        for rule in broken
    ]
    return allowed, violations


def _room_free(room: Room, start: datetime, end: datetime, now: datetime) -> bool:
    if any(overlaps(start, end, c_start, c_end) for c_start, c_end in room.closures):
        return False
    return Occupancy(room.capacity, room.busy, now).has_room(start, end)
