"""Availability engine, pure domain (SPEC BR-01..BR-06, BR-17; Phase 3 T-P3-01..15)."""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st

from appointments.domain.slots import (
    Busy,
    ResourceSchedule,
    Room,
    SlotRequest,
    StayRequest,
    StayRuleData,
    StayRuleViolation,
    WeeklyBlock,
    find_slots,
    find_stay,
)

TZ = ZoneInfo("Europe/Bucharest")
ONE_DAY = timedelta(days=1)
NOW = datetime(2026, 3, 2, 6, 0, tzinfo=UTC)  # Monday 08:00 in Bucharest (UTC+2)
TUESDAY = date(2026, 3, 3)
DOCTOR = uuid.UUID(int=1)


def local(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=TZ)


def block(weekday: int = 2, start: str = "09:00", end: str = "12:00", **kw: Any) -> WeeklyBlock:
    def minutes(v: str) -> int:
        h, m = v.split(":")
        return int(h) * 60 + int(m)

    values: dict[str, Any] = {"valid_from": date(2026, 1, 1), "valid_to": None, "location_id": None}
    return WeeklyBlock(weekday, minutes(start), minutes(end), **(values | kw))


def resource(**kw: Any) -> ResourceSchedule:
    values: dict[str, Any] = {
        "resource_id": DOCTOR,
        "name": "Dr. Popescu",
        "capacity": 1,
        "seats": None,
        "default_location_id": None,
        "blocks": (block(),),
        "closures": (),
        "extra_openings": (),
        "busy": (),
    }
    return ResourceSchedule(**(values | kw))


def request(**kw: Any) -> SlotRequest:
    values: dict[str, Any] = {
        "now": NOW,
        "time_zone": TZ,
        "duration_minutes": 30,
        "buffer_minutes": 0,
        "min_lead_minutes": 0,
        "max_horizon_days": 60,
        "window_from": local(TUESDAY, 0),
        "window_to": local(TUESDAY + timedelta(days=1), 0),
        "part_of_day": None,
        "party_size": None,
        "limit": 100,
    }
    return SlotRequest(**(values | kw))


def starts(resources: list[ResourceSchedule], req: SlotRequest | None = None) -> list[str]:
    result = find_slots(resources, req or request())
    return [s.start.astimezone(TZ).strftime("%H:%M") for s in result.slots]


# --- T-P3-01 -------------------------------------------------------------------------------


def test_T_P3_01_block_0900_1200_30_min_service_gives_six_slots() -> None:
    result = find_slots([resource()], request())
    assert [s.start for s in result.slots] == [
        local(TUESDAY, 9) + timedelta(minutes=30 * i) for i in range(6)
    ]
    assert all(s.end - s.start == timedelta(minutes=30) for s in result.slots)
    assert all(s.resource_id == DOCTOR for s in result.slots)
    assert result.none_reason is None


# --- T-P3-02 -------------------------------------------------------------------------------


def test_T_P3_02_buffer_spaces_slots_and_last_slot_ends_inside_the_block() -> None:
    assert starts([resource()], request(buffer_minutes=10)) == [
        "09:00",
        "09:40",
        "10:20",
        "11:00",
    ]  # 11:40 would end at 12:10, outside the block
    longer = resource(blocks=(block(end="12:10"),))
    assert starts([longer], request(buffer_minutes=10))[-1] == "11:40"  # ends at 12:10


# --- T-P3-03 -------------------------------------------------------------------------------


def test_T_P3_03_closed_exception_removes_overlapping_slots_and_keeps_the_grid() -> None:
    closed = resource(closures=((local(TUESDAY, 9, 45), local(TUESDAY, 10, 15)),))
    assert starts([closed], request(buffer_minutes=10)) == ["09:00", "10:20", "11:00"]


def test_T_P3_03_closure_covering_the_day_removes_every_slot() -> None:
    closed = resource(closures=((local(TUESDAY, 0), local(TUESDAY, 23, 59)),))
    result = find_slots([closed], request())
    assert result.slots == []
    assert result.none_reason == "no_capacity"


# --- T-P3-04 -------------------------------------------------------------------------------


def test_T_P3_04_extra_opening_adds_slots_outside_blocks() -> None:
    extra = resource(extra_openings=((local(TUESDAY, 14), local(TUESDAY, 15)),))
    assert starts([extra]) == [
        "09:00",
        "09:30",
        "10:00",
        "10:30",
        "11:00",
        "11:30",
        "14:00",
        "14:30",
    ]
    no_blocks = resource(blocks=(), extra_openings=((local(TUESDAY, 14), local(TUESDAY, 15)),))
    assert starts([no_blocks]) == ["14:00", "14:30"]


def test_T_P3_04_extra_opening_adjoining_a_block_extends_its_grid() -> None:
    extra = resource(extra_openings=((local(TUESDAY, 12), local(TUESDAY, 13)),))
    assert starts([extra], request(buffer_minutes=10))[-3:] == ["11:00", "11:40", "12:20"]


def test_T_P3_04_extra_opening_wins_over_a_closure() -> None:
    both = resource(
        closures=((local(TUESDAY, 0), local(TUESDAY, 23, 59)),),
        extra_openings=((local(TUESDAY, 10), local(TUESDAY, 11)),),
    )
    assert starts([both]) == ["10:00", "10:30"]


# --- T-P3-05 -------------------------------------------------------------------------------


def _busy(status: str, **kw: Any) -> Busy:
    return Busy(local(TUESDAY, 10), local(TUESDAY, 10, 30), status, **kw)


def test_T_P3_05_held_booked_confirmed_remove_slots() -> None:
    hold_until = NOW + timedelta(minutes=5)
    for busy in (_busy("held", hold_expires_at=hold_until), _busy("booked"), _busy("confirmed")):
        assert "10:00" not in starts([resource(busy=(busy,))]), busy.status


def test_T_P3_05_cancelled_expired_and_final_states_do_not_remove_slots() -> None:
    for status in ("cancelled", "expired", "completed", "no_show"):
        assert "10:00" in starts([resource(busy=(_busy(status),))]), status


def test_T_P3_05_hold_past_its_expiry_counts_as_free() -> None:
    lapsed = _busy("held", hold_expires_at=NOW)
    assert "10:00" in starts([resource(busy=(lapsed,))])


def test_T_P3_05_partial_overlap_removes_the_slot() -> None:
    busy = Busy(local(TUESDAY, 10, 15), local(TUESDAY, 10, 45), "booked")
    assert starts([resource(busy=(busy,))]) == ["09:00", "09:30", "11:00", "11:30"]


# --- T-P3-06 -------------------------------------------------------------------------------


def test_T_P3_06_capacity_2_slot_stays_available_until_two_overlapping_active() -> None:
    one = (_busy("booked"),)
    two = (_busy("booked"), _busy("held", hold_expires_at=NOW + timedelta(minutes=5)))
    assert "10:00" in starts([resource(capacity=2, busy=one)])
    assert "10:00" not in starts([resource(capacity=2, busy=two)])
    assert "10:00" in starts([resource(capacity=2, busy=(*one, _busy("cancelled")))])


# --- T-P3-07 -------------------------------------------------------------------------------

TABLE_2 = uuid.UUID(int=2)
TABLE_6 = uuid.UUID(int=6)


def test_T_P3_07_party_size_above_seats_excludes_the_table() -> None:
    tables = [
        resource(resource_id=TABLE_2, name="T2", seats=2),
        resource(resource_id=TABLE_6, name="T6", seats=6),
    ]
    result = find_slots(tables, request(party_size=4))
    assert {s.resource_id for s in result.slots} == {TABLE_6}
    assert {s.resource_id for s in find_slots(tables, request(party_size=2)).slots} == {
        TABLE_2,
        TABLE_6,
    }


def test_T_P3_07_no_table_large_enough_is_no_resources() -> None:
    result = find_slots([resource(seats=2)], request(party_size=3))
    assert (result.slots, result.none_reason) == ([], "no_resources")


def test_T_P3_07_resource_without_seats_is_not_limited_by_party_size() -> None:
    assert len(find_slots([resource(seats=None)], request(party_size=12)).slots) == 6


# --- T-P3-08 -------------------------------------------------------------------------------


def test_T_P3_08_slots_before_now_plus_lead_are_excluded() -> None:
    now = local(TUESDAY, 8, 0).astimezone(UTC)
    assert starts([resource()], request(now=now, min_lead_minutes=120)) == [
        "10:00",
        "10:30",
        "11:00",
        "11:30",
    ]  # 10:00 is exactly now + 120 min: allowed


def test_T_P3_08_slots_after_max_horizon_are_excluded() -> None:
    now = local(TUESDAY - timedelta(days=1), 10, 15).astimezone(UTC)
    assert starts([resource()], request(now=now, max_horizon_days=1)) == [
        "09:00",
        "09:30",
        "10:00",
    ]  # 10:15 next day is the horizon; 10:30 is past it


def test_T_P3_08_requested_range_outside_the_window_is_outside_booking_window() -> None:
    too_soon = find_slots(
        [resource()], request(now=local(TUESDAY, 9).astimezone(UTC), min_lead_minutes=24 * 60)
    )
    assert (too_soon.slots, too_soon.none_reason) == ([], "outside_booking_window")
    too_far = find_slots([resource()], request(now=NOW - timedelta(days=30), max_horizon_days=7))
    assert (too_far.slots, too_far.none_reason) == ([], "outside_booking_window")


def test_T_P3_08_default_range_runs_from_now_to_the_horizon() -> None:
    result = find_slots([resource()], request(window_from=None, window_to=None, limit=1000))
    days = sorted({s.start.astimezone(TZ).date() for s in result.slots})
    assert days[0] == TUESDAY
    assert days[-1] <= (NOW + timedelta(days=60)).astimezone(TZ).date()
    assert len(days) == 9  # every Tuesday within 60 days of Monday 2 March


# --- T-P3-09 -------------------------------------------------------------------------------


def test_T_P3_09_schedule_block_validity_dates_are_respected() -> None:
    before = resource(blocks=(block(valid_from=TUESDAY + timedelta(days=1)),))
    after = resource(blocks=(block(valid_from=date(2026, 1, 1), valid_to=TUESDAY - ONE_DAY),))
    first_day = resource(blocks=(block(valid_from=TUESDAY, valid_to=TUESDAY),))
    assert starts([before]) == []
    assert starts([after]) == []
    assert len(starts([first_day])) == 6  # valid_to is inclusive


# --- T-P3-10 -------------------------------------------------------------------------------

SPRING_FORWARD = date(2026, 3, 29)  # Sunday: 03:00 EET -> 04:00 EEST
FALL_BACK = date(2026, 10, 25)  # Sunday: 04:00 EEST -> 03:00 EET


def _day(day: date, b: WeeklyBlock, now: datetime | None = None) -> list[datetime]:
    req = request(
        now=now or datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(days=7),
        window_from=datetime(day.year, day.month, day.day, tzinfo=TZ),
        window_to=datetime(day.year, day.month, day.day, tzinfo=TZ) + ONE_DAY,
    )
    return [s.start for s in find_slots([resource(blocks=(b,))], req).slots]


def test_T_P3_10_wall_times_kept_across_spring_forward() -> None:
    sunday = block(weekday=7)
    before, on = _day(SPRING_FORWARD - timedelta(days=7), sunday), _day(SPRING_FORWARD, sunday)
    assert before[0] == datetime(2026, 3, 22, 7, 0, tzinfo=UTC)  # 09:00 EET (+02)
    assert on[0] == datetime(2026, 3, 29, 6, 0, tzinfo=UTC)  # 09:00 EEST (+03)
    assert [s.astimezone(TZ).strftime("%H:%M%z") for s in on] == [
        f"{h}+0300" for h in ("09:00", "09:30", "10:00", "10:30", "11:00", "11:30")
    ]


def test_T_P3_10_wall_times_kept_across_fall_back() -> None:
    sunday = block(weekday=7)
    before, on = _day(FALL_BACK - timedelta(days=7), sunday), _day(FALL_BACK, sunday)
    assert before[0] == datetime(2026, 10, 18, 6, 0, tzinfo=UTC)  # 09:00 EEST (+03)
    assert on[0] == datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # 09:00 EET (+02)


def test_T_P3_10_block_over_the_spring_gap_has_its_real_length() -> None:
    night = block(weekday=7, start="02:00", end="05:00")  # 2 real hours on 29 March
    on = _day(SPRING_FORWARD, night)
    assert [s.astimezone(TZ).strftime("%H:%M") for s in on] == ["02:00", "02:30", "04:00", "04:30"]
    assert on[0] == datetime(2026, 3, 29, 0, 0, tzinfo=UTC)


def test_T_P3_10_block_over_the_repeated_hour_has_its_real_length() -> None:
    night = block(weekday=7, start="02:00", end="05:00")  # 4 real hours on 25 October
    on = _day(FALL_BACK, night)
    assert len(on) == 8
    assert on[0] == datetime(2026, 10, 24, 23, 0, tzinfo=UTC)
    assert on[-1] == datetime(2026, 10, 25, 2, 30, tzinfo=UTC)  # 04:30 EET


@given(
    day=st.dates(min_value=date(2026, 1, 1), max_value=date(2027, 12, 31)),
    hour=st.integers(min_value=5, max_value=20),
)
def test_T_P3_10_property_first_slot_keeps_the_block_wall_time(day: date, hour: int) -> None:
    b = block(weekday=day.isoweekday(), start=f"{hour:02d}:00", end=f"{hour + 3:02d}:00")
    first = _day(day, b)[0]
    wall = datetime(day.year, day.month, day.day, hour, tzinfo=TZ)
    assert first == wall
    assert first.astimezone(TZ).hour == hour
    assert first.astimezone(TZ).utcoffset() == wall.utcoffset()  # +02 in winter, +03 in summer


# --- T-P3-11 -------------------------------------------------------------------------------

DAY = date(2026, 3, 29)  # a DST day on purpose


@st.composite
def minute_intervals(draw: st.DrawFn) -> tuple[int, int]:
    start = draw(st.integers(min_value=0, max_value=1430))
    return start, draw(st.integers(min_value=start + 1, max_value=1440))


def _at(minute: int) -> datetime:
    """Absolute time `minute` real minutes after local midnight of DAY."""
    return datetime(DAY.year, DAY.month, DAY.day, tzinfo=TZ).astimezone(UTC) + timedelta(
        minutes=minute
    )


@st.composite
def schedules(draw: st.DrawFn) -> tuple[ResourceSchedule, SlotRequest]:
    blocks: list[WeeklyBlock] = []
    used: list[tuple[int, int]] = []
    for lo, hi in draw(st.lists(minute_intervals(), max_size=3)):
        if all(hi <= a or b <= lo for a, b in used):  # blocks of one resource never overlap
            used.append((lo, hi))
            blocks.append(WeeklyBlock(7, lo, hi, DAY, DAY, None))
    intervals = minute_intervals()
    closures = draw(st.lists(intervals, max_size=3))
    extras = draw(st.lists(intervals, max_size=2))
    busy = [
        Busy(
            _at(lo),
            _at(hi),
            draw(st.sampled_from(["held", "booked", "confirmed", "cancelled"])),
            hold_expires_at=_at(1500),
        )
        for lo, hi in draw(st.lists(intervals, max_size=5))
    ]
    res = resource(
        blocks=tuple(blocks),
        closures=tuple((_at(a), _at(b)) for a, b in closures),
        extra_openings=tuple((_at(a), _at(b)) for a, b in extras),
        busy=tuple(busy),
    )
    req = request(
        now=_at(0) - timedelta(days=1),
        window_from=_at(-60),
        window_to=_at(1500),
        duration_minutes=draw(st.integers(min_value=5, max_value=120)),
        buffer_minutes=draw(st.integers(min_value=0, max_value=30)),
        limit=10_000,
    )
    return res, req


def _open_minute(res: ResourceSchedule, moment: datetime) -> bool:
    """Oracle: the minute starting at `moment` is in (blocks - closures) or an extra opening."""
    end = moment + timedelta(minutes=1)
    if any(s <= moment and end <= e for s, e in res.extra_openings):
        return True
    midnight = datetime(DAY.year, DAY.month, DAY.day, tzinfo=TZ)
    in_block = any(
        (midnight + timedelta(minutes=b.start_minute)).astimezone(UTC) <= moment
        and end <= (midnight + timedelta(minutes=b.end_minute)).astimezone(UTC)
        for b in res.blocks
    )
    return in_block and not any(s < end and moment < e for s, e in res.closures)


@settings(max_examples=200, deadline=None)
@given(schedules())
def test_T_P3_11_property_slots_avoid_active_appointments_and_lie_inside_openings(
    case: tuple[ResourceSchedule, SlotRequest],
) -> None:
    res, req = case
    for slot in find_slots([res], req).slots:
        for busy in res.busy:
            if busy.status != "cancelled":
                assert not (slot.start < busy.end and busy.start < slot.end)
        minute = slot.start
        while minute < slot.end:
            assert _open_minute(res, minute), (slot, minute)
            minute += timedelta(minutes=1)


# --- T-P3-12 -------------------------------------------------------------------------------

NURSE = uuid.UUID(int=3)


def _two_people() -> list[ResourceSchedule]:
    return [
        resource(blocks=(block(start="09:00", end="10:00"), block(start="15:00", end="18:00"))),
        resource(resource_id=NURSE, name="Nurse", blocks=(block(start="08:15", end="09:45"),)),
    ]


def test_T_P3_12_nearest_first_across_resources_with_limit() -> None:
    result = find_slots(_two_people(), request(limit=4))
    assert [(s.start.astimezone(TZ).strftime("%H:%M"), s.resource_name) for s in result.slots] == [
        ("08:15", "Nurse"),
        ("08:45", "Nurse"),
        ("09:00", "Dr. Popescu"),
        ("09:15", "Nurse"),
    ]


def test_T_P3_12_part_of_day_filters_by_local_start() -> None:
    morning = starts(_two_people(), request(part_of_day="morning"))
    assert morning == ["08:15", "08:45", "09:00", "09:15", "09:30"]
    afternoon = starts(_two_people(), request(part_of_day="afternoon"))
    assert afternoon == ["15:00", "15:30", "16:00", "16:30"]
    assert starts(_two_people(), request(part_of_day="evening")) == ["17:00", "17:30"]


def test_T_P3_12_part_of_day_bounds() -> None:
    from appointments.domain.slots import part_of_day

    assert [part_of_day(local(TUESDAY, h, m)) for h, m in ((0, 0), (11, 59), (12, 0))] == [
        "morning",
        "morning",
        "afternoon",
    ]
    assert [part_of_day(local(TUESDAY, h, m)) for h, m in ((16, 59), (17, 0), (23, 59))] == [
        "afternoon",
        "evening",
        "evening",
    ]


def test_T_P3_12_equal_starts_order_by_resource_name_then_id() -> None:
    twins = [
        resource(resource_id=uuid.UUID(int=9), name="B"),
        resource(resource_id=uuid.UUID(int=8), name="A"),
        resource(resource_id=uuid.UUID(int=7), name="A"),
    ]
    first = find_slots(twins, request(limit=3)).slots
    assert [s.resource_id.int for s in first] == [7, 8, 9]


# --- T-P3-13 -------------------------------------------------------------------------------


def test_T_P3_13_none_reason_no_resources_when_the_service_has_none() -> None:
    assert find_slots([], request()).none_reason == "no_resources"


def test_T_P3_13_none_reason_precedence() -> None:
    far = request(now=NOW - timedelta(days=30), max_horizon_days=7, party_size=9)
    assert find_slots([resource(seats=2)], far).none_reason == "no_resources"
    assert find_slots([resource()], far).none_reason == "outside_booking_window"
    full = resource(busy=(Busy(local(TUESDAY, 9), local(TUESDAY, 12), "booked"),))
    assert find_slots([full], request()).none_reason == "no_capacity"
    assert find_slots([resource(blocks=())], request()).none_reason == "no_capacity"


def test_T_P3_13_part_of_day_with_nothing_left_is_no_capacity() -> None:
    assert find_slots([resource()], request(part_of_day="evening")).none_reason == "no_capacity"


# --- T-P3-14 -------------------------------------------------------------------------------

CHECK_IN, CHECK_OUT = time(14, 0), time(11, 0)
ARRIVAL = date(2026, 3, 10)  # Tuesday


def room(n: int, room_type: str | None = "double", seats: int | None = 2, **kw: Any) -> Room:
    values: dict[str, Any] = {"capacity": 1, "closures": (), "busy": ()}
    return Room(uuid.UUID(int=100 + n), f"Room {n}", room_type, seats, **(values | kw))


def stay(**kw: Any) -> StayRequest:
    values: dict[str, Any] = {
        "now": NOW,
        "time_zone": TZ,
        "check_in": ARRIVAL,
        "check_out": ARRIVAL + timedelta(days=3),
        "guests": 2,
        "check_in_time": CHECK_IN,
        "check_out_time": CHECK_OUT,
        "min_lead_minutes": 120,
        "max_horizon_days": 60,
    }
    return StayRequest(**(values | kw))


def night(day: date, status: str = "booked") -> Busy:
    """One night from `day` 14:00 to the next day 11:00."""
    return Busy(
        datetime.combine(day, CHECK_IN, TZ), datetime.combine(day + ONE_DAY, CHECK_OUT, TZ), status
    )


def test_T_P3_14_stay_period_uses_check_in_and_check_out_times() -> None:
    result = find_stay([room(1)], [], stay())
    assert result.check_in_at == datetime(2026, 3, 10, 12, 0, tzinfo=UTC)  # 14:00 +02
    assert result.check_out_at == datetime(2026, 3, 13, 9, 0, tzinfo=UTC)  # 11:00 +02
    assert result.nights == 3
    assert [r.name for r in result.rooms] == ["Room 1"]
    assert result.none_reason is None


def test_T_P3_14_partly_booked_rooms_are_excluded() -> None:
    rooms = [
        room(1, busy=(night(ARRIVAL + ONE_DAY),)),  # second night taken
        room(2, busy=(night(ARRIVAL - ONE_DAY), night(ARRIVAL + timedelta(days=3)))),  # around
        room(3, busy=(night(ARRIVAL, "cancelled"),)),
        room(4, closures=((local(ARRIVAL + ONE_DAY, 0), local(ARRIVAL + ONE_DAY, 23)),)),
    ]
    assert [r.name for r in find_stay(rooms, [], stay()).rooms] == ["Room 2", "Room 3"]


def test_T_P3_14_guests_above_seats_exclude_the_room_and_rooms_sort_by_name() -> None:
    rooms = [room(3, seats=4), room(2, seats=2), room(1, seats=None)]
    assert [r.name for r in find_stay(rooms, [], stay(guests=3)).rooms] == ["Room 1", "Room 3"]
    none = find_stay([room(1)], [], stay(guests=3))
    assert (none.rooms, none.none_reason) == ([], "no_resources")


def test_T_P3_14_capacity_n_room_type_free_until_full() -> None:
    dorm = room(1, capacity=2, busy=(night(ARRIVAL),))
    assert len(find_stay([dorm], [], stay()).rooms) == 1
    full = room(1, capacity=2, busy=(night(ARRIVAL), night(ARRIVAL + ONE_DAY)))
    assert find_stay([full], [], stay()).none_reason == "no_capacity"


def test_T_P3_14_check_in_outside_booking_window() -> None:
    soon = find_stay([room(1)], [], stay(now=datetime.combine(ARRIVAL, time(13), TZ)))
    assert soon.none_reason == "outside_booking_window"
    far = find_stay([room(1)], [], stay(max_horizon_days=5))
    assert far.none_reason == "outside_booking_window"


# --- T-P3-15 -------------------------------------------------------------------------------


def rule(**kw: Any) -> StayRuleData:
    values: dict[str, Any] = {
        "room_type": "double",
        "date_from": date(2026, 3, 1),
        "date_to": date(2026, 3, 31),
        "min_nights": None,
        "max_nights": None,
        "closed_to_arrival": False,
        "closed_to_departure": False,
        "min_advance_days": None,
        "max_advance_days": None,
    }
    return StayRuleData(**(values | kw))


def violations(rules: list[StayRuleData], req: StayRequest | None = None) -> list[str]:
    try:
        find_stay([room(1)], rules, req or stay())
    except StayRuleViolation as error:
        return [v.rule for v in error.violations]
    return []


def test_T_P3_15_min_and_max_nights() -> None:
    assert violations([rule(min_nights=4)]) == ["min_nights"]
    assert violations([rule(min_nights=3, max_nights=3)]) == []
    assert violations([rule(max_nights=2)]) == ["max_nights"]


def test_T_P3_15_closed_to_arrival_uses_the_arrival_date() -> None:
    closed = rule(date_from=ARRIVAL, date_to=ARRIVAL, closed_to_arrival=True)
    assert violations([closed]) == ["closed_to_arrival"]
    assert (
        violations([closed], stay(check_in=ARRIVAL + ONE_DAY, check_out=ARRIVAL + timedelta(4)))
        == []
    )


def test_T_P3_15_closed_to_departure_uses_the_rule_covering_the_departure_date() -> None:
    departure = ARRIVAL + timedelta(days=3)
    closed = rule(date_from=departure, date_to=departure, closed_to_departure=True)
    assert violations([closed]) == ["closed_to_departure"]
    assert violations([closed], stay(check_out=departure + ONE_DAY)) == []


def test_T_P3_15_min_and_max_advance_days_from_today_local() -> None:
    # today (local) is 2 March; arrival 10 March is 8 days ahead
    assert violations([rule(min_advance_days=9)]) == ["min_advance_days"]
    assert violations([rule(min_advance_days=8, max_advance_days=8)]) == []
    assert violations([rule(max_advance_days=7)]) == ["max_advance_days"]


def test_T_P3_15_rules_apply_per_room_type() -> None:
    rooms = [room(1, "double"), room(2, "suite"), room(3, None)]
    result = find_stay(rooms, [rule(min_nights=5)], stay())
    assert [r.name for r in result.rooms] == ["Room 2", "Room 3"]
    other_type = rule(room_type="suite", min_nights=5)
    assert [r.name for r in find_stay([room(1)], [other_type], stay()).rooms] == ["Room 1"]


def test_T_P3_15_violation_when_every_candidate_room_type_is_ruled_out() -> None:
    rooms = [room(1, "double"), room(2, "suite"), room(9, "suite", seats=1)]
    rules = [rule(min_nights=5), rule(room_type="suite", closed_to_arrival=True)]
    try:
        find_stay(rooms, rules, stay())
    except StayRuleViolation as error:
        found = sorted((v.room_type, v.rule) for v in error.violations)
        assert found == [("double", "min_nights"), ("suite", "closed_to_arrival")]
    else:
        raise AssertionError("expected StayRuleViolation")


def test_T_P3_15_rules_outside_the_arrival_date_do_not_apply() -> None:
    assert (
        violations([rule(date_from=date(2026, 4, 1), date_to=date(2026, 4, 30), min_nights=9)])
        == []
    )
