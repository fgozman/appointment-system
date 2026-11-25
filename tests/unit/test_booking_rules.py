"""Pure booking rules (domain/booking.py): BR-03, BR-04, BR-08, BR-15, required fields."""

import uuid
from datetime import UTC, datetime, timedelta

from appointments.domain import booking
from appointments.domain.slots import Slot

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def test_T_P4_05_missing_fields_lists_absent_null_and_blank_keys_in_service_order() -> None:
    required = [{"key": "a"}, {"key": "b"}, {"key": "c"}, {"key": "d"}, {"key": "e"}]
    data = {"a": "x", "c": None, "d": " ", "e": 0, "extra": "y"}
    assert booking.missing_fields(required, data) == ["b", "c", "d"]
    assert booking.missing_fields([], {}) == []


def test_T_P4_06_booking_window_is_inclusive_at_both_ends() -> None:
    def inside(start: datetime) -> bool:
        return booking.in_booking_window(start, NOW, 120, 60)

    assert inside(NOW + timedelta(minutes=120))
    assert inside(NOW + timedelta(days=60))
    assert not inside(NOW + timedelta(minutes=119, seconds=59))
    assert not inside(NOW + timedelta(days=60, seconds=1))


def test_T_P4_02_nearest_ranks_by_distance_then_start_then_name() -> None:
    def slot(minutes: int, name: str) -> Slot:
        start = NOW + timedelta(minutes=minutes)
        return Slot(start, start + timedelta(minutes=30), uuid.uuid4(), name, None)

    slots = [slot(-30, "B"), slot(60, "A"), slot(30, "A"), slot(-30, "A"), slot(0, "Z")]
    ranked = booking.nearest(slots, NOW, 4)
    assert [(int((s.start - NOW).total_seconds() // 60), s.resource_name) for s in ranked] == [
        (0, "Z"),
        (-30, "A"),
        (-30, "B"),
        (30, "A"),
    ]


def test_T_P4_08_restriction_is_active_until_restricted_until() -> None:
    block = {"action": "block"}
    assert booking.active_restriction(block, None, NOW) == booking.Restriction("block", None)
    later = NOW + timedelta(seconds=1)
    assert booking.active_restriction(block, later, NOW) == booking.Restriction("block", None)
    assert booking.active_restriction(block, NOW, NOW) is None
    assert booking.active_restriction(None, None, NOW) is None
    assert booking.active_restriction({"action": "warn"}, None, NOW) is None


def test_T_P4_07_limit_active_restriction_caps_the_policy_limit() -> None:
    limited = booking.Restriction("limit_active", 1)
    assert booking.client_limit(2, None) == 2
    assert booking.client_limit(2, limited) == 1
    assert booking.client_limit(1, booking.Restriction("limit_active", 3)) == 1
