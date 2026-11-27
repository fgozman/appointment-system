"""Pure waitlist rules (SPEC 5.3, BR-16, Flow D; Phase 7)."""

import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from appointments.domain import waitlist as rules
from appointments.domain.appointment_states import InvalidTransitionError

TZ = ZoneInfo("Europe/Bucharest")

# --- SPEC 5.3 state tables ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("waiting", "offered"),
        ("offered", "fulfilled"),
        ("offered", "waiting"),
        ("waiting", "withdrawn"),
        ("offered", "withdrawn"),
        ("waiting", "expired"),
        ("offered", "expired"),
    ],
)
def test_T_P7_01_entry_transitions_allowed(current: str, target: str) -> None:
    assert rules.entry_transition(current, target) == target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("waiting", "fulfilled"),
        ("fulfilled", "waiting"),
        ("withdrawn", "waiting"),
        ("expired", "offered"),
        ("fulfilled", "withdrawn"),
    ],
)
def test_T_P7_01_entry_transitions_forbidden(current: str, target: str) -> None:
    with pytest.raises(InvalidTransitionError):
        rules.entry_transition(current, target)


@pytest.mark.parametrize("target", ["accepted", "declined", "expired", "taken"])
def test_T_P7_05_offer_transitions_from_open(target: str) -> None:
    assert rules.offer_transition("open", target) == target


@pytest.mark.parametrize("current", ["accepted", "declined", "expired", "taken"])
def test_T_P7_05_closed_offers_are_final(current: str) -> None:
    with pytest.raises(InvalidTransitionError):
        rules.offer_transition(current, "accepted")


# --- Preferred times (T-P7-02) --------------------------------------------------------------


def test_T_P7_02_no_preferred_times_means_any_time() -> None:
    assert rules.matches_preferred_times(datetime(2026, 3, 3, 7, 0, tzinfo=UTC), TZ, ())


def test_T_P7_02_preferred_times_in_company_wall_time() -> None:
    morning = (rules.PreferredTime(None, time(9), None),)
    # 07:00 UTC is 09:00 in Bucharest (winter), inside [09:00, 24:00)
    assert rules.matches_preferred_times(datetime(2026, 3, 3, 7, 0, tzinfo=UTC), TZ, morning)
    # 06:59 UTC is 08:59 local: outside
    assert not rules.matches_preferred_times(datetime(2026, 3, 3, 6, 59, tzinfo=UTC), TZ, morning)


def test_T_P7_02_preferred_times_end_is_exclusive_and_weekdays_filter() -> None:
    tuesday_morning = (rules.PreferredTime((2,), time(9), time(10)),)
    assert rules.matches_preferred_times(
        datetime(2026, 3, 3, 7, 30, tzinfo=UTC), TZ, tuesday_morning
    )
    assert not rules.matches_preferred_times(
        datetime(2026, 3, 3, 8, 0, tzinfo=UTC), TZ, tuesday_morning
    )
    wednesday = datetime(2026, 3, 4, 7, 30, tzinfo=UTC)
    assert not rules.matches_preferred_times(wednesday, TZ, tuesday_morning)


# --- Matching (T-P7-02) ---------------------------------------------------------------------

SERVICE = uuid.UUID(int=1)
DOCTOR = uuid.UUID(int=2)
SLOT = rules.FreedSlot(
    SERVICE,
    DOCTOR,
    datetime(2026, 3, 3, 7, 30, tzinfo=UTC),
    datetime(2026, 3, 3, 8, 0, tzinfo=UTC),
    seats=2,
)


def candidate(**values: Any) -> rules.Candidate:
    defaults: dict[str, Any] = {
        "id": uuid.uuid4(),
        "client_id": uuid.uuid4(),
        "service_id": SERVICE,
        "resource_id": None,
        "wanted_from": datetime(2026, 3, 3, 7, 0, tzinfo=UTC),
        "wanted_to": datetime(2026, 3, 3, 10, 0, tzinfo=UTC),
        "preferred_times": (),
        "party_size": None,
        "joined_at": datetime(2026, 3, 1, tzinfo=UTC),
    }
    return rules.Candidate(**(defaults | values))


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, True),
        ({"resource_id": DOCTOR}, True),
        ({"resource_id": uuid.UUID(int=3)}, False),
        ({"service_id": uuid.UUID(int=3)}, False),
        ({"wanted_from": datetime(2026, 3, 3, 7, 30, tzinfo=UTC)}, True),  # inclusive start
        ({"wanted_from": datetime(2026, 3, 3, 7, 31, tzinfo=UTC)}, False),
        ({"wanted_to": datetime(2026, 3, 3, 7, 30, tzinfo=UTC)}, False),  # exclusive end
        ({"party_size": 2}, True),
        ({"party_size": 3}, False),
        ({"preferred_times": (rules.PreferredTime(None, time(10), None),)}, False),
    ],
)
def test_T_P7_02_entry_matches_service_resource_range_times_party(
    values: dict[str, Any], expected: bool
) -> None:
    assert rules.matches(candidate(**values), SLOT, TZ) is expected


def test_T_P7_02_unlimited_seats_fit_any_party() -> None:
    slot = rules.FreedSlot(SERVICE, DOCTOR, SLOT.start, SLOT.end, seats=None)
    assert rules.matches(candidate(party_size=40), slot, TZ)


# --- Priority and modes (T-P7-04) -----------------------------------------------------------


def test_T_P7_04_priority_orders_by_joining_time() -> None:
    old = candidate(joined_at=datetime(2026, 1, 1, tzinfo=UTC))
    new = candidate(joined_at=datetime(2026, 2, 1, tzinfo=UTC))
    assert rules.in_priority_order([new, old], "longest_waiting") == [old, new]
    assert rules.in_priority_order([old, new], "most_recent") == [new, old]


@pytest.mark.parametrize(
    ("mode", "available", "expected"),
    [
        ("sequential", 7, 1),
        ("batch", 7, 5),
        ("batch", 3, 3),
        ("broadcast", 7, 7),
        ("sequential", 0, 0),
    ],
)
def test_T_P7_04_how_many_offers_per_round(mode: str, available: int, expected: int) -> None:
    assert rules.offers_per_round(mode, 5, available) == expected


# --- Offer window (T-P7-03) -----------------------------------------------------------------

POLICY = {
    "offer_window_near_minutes": 30,
    "offer_window_far_minutes": 240,
    "near_threshold_hours": 24,
}


def test_T_P7_03_near_and_far_offer_windows() -> None:
    now = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
    near = now + timedelta(hours=24)
    far = now + timedelta(hours=24, minutes=1)
    assert rules.offer_expiry(now, near, POLICY) == now + timedelta(minutes=30)
    assert rules.offer_expiry(now, far, POLICY) == now + timedelta(minutes=240)


def test_T_P7_03_the_offer_window_ends_at_the_latest_at_the_slot_start() -> None:
    now = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
    start = now + timedelta(minutes=10)
    assert rules.offer_expiry(now, start, POLICY) == start


# --- Daily cap (T-P7-08) --------------------------------------------------------------------


def test_T_P7_08_the_offer_day_is_the_company_local_calendar_day() -> None:
    # 22:30 UTC on 2 March is 00:30 on 3 March in Bucharest
    first, last = rules.local_day(datetime(2026, 3, 2, 22, 30, tzinfo=UTC), TZ)
    assert first == datetime(2026, 3, 2, 22, 0, tzinfo=UTC)
    assert last == datetime(2026, 3, 3, 22, 0, tzinfo=UTC)


def test_T_P7_08_local_day_across_a_dst_change() -> None:
    # 29 March 2026 is 23 hours long in Bucharest
    first, last = rules.local_day(datetime(2026, 3, 29, 12, 0, tzinfo=UTC), TZ)
    assert last - first == timedelta(hours=23)


# --- Quiet hours (T-P7-10) ------------------------------------------------------------------


def test_T_P7_10_offers_in_quiet_hours_are_sent_at_their_end() -> None:
    from appointments.domain.reminders import QuietHours, after_quiet_hours

    quiet = QuietHours(time(21), time(8), TZ)
    evening = datetime(2026, 3, 2, 20, 0, tzinfo=UTC)  # 22:00 local
    early = datetime(2026, 3, 3, 5, 0, tzinfo=UTC)  # 07:00 local
    day = datetime(2026, 3, 3, 9, 0, tzinfo=UTC)  # 11:00 local
    morning = datetime(2026, 3, 3, 6, 0, tzinfo=UTC)  # 08:00 local
    assert after_quiet_hours(evening, quiet) == morning
    assert after_quiet_hours(early, quiet) == morning
    assert after_quiet_hours(day, quiet) == day
    assert after_quiet_hours(evening, QuietHours(time(8), time(8), TZ)) == evening
