"""T-P5-05 (one reminder per offset, past offsets skipped) and T-P5-06 (BR-09 quiet hours,
both branches) on the pure reminder schedule."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given
from hypothesis import strategies as st

from appointments.domain.reminders import QuietHours, in_quiet_hours, reminder_schedule

TZ = ZoneInfo("Europe/Bucharest")
QUIET = QuietHours(time(21, 0), time(8, 0), TZ)


def local(day: int, hh: int, mm: int = 0, month: int = 3) -> datetime:
    return datetime(2026, month, day, hh, mm, tzinfo=TZ)


def test_T_P5_05_one_reminder_per_offset() -> None:
    start = local(4, 10)
    schedule = reminder_schedule(start, local(2, 11), [1440, 120], QUIET)
    assert schedule == [(1440, local(3, 10)), (120, local(4, 8))]


def test_T_P5_05_offsets_already_past_are_skipped() -> None:
    schedule = reminder_schedule(local(4, 10), local(4, 7), [1440, 120], QUIET)
    assert schedule == [(120, local(4, 8))]
    assert reminder_schedule(local(4, 10), local(4, 9), [1440, 120], QUIET) == []


def test_T_P5_06_quiet_hours_move_to_their_end() -> None:
    # 07:00 is quiet; 08:00 is before the 10:00 start
    assert reminder_schedule(local(4, 10), local(2, 11), [180], QUIET) == [(180, local(4, 8))]
    # 22:00 the evening before moves to 08:00
    assert reminder_schedule(local(4, 10), local(2, 11), [720], QUIET) == [(720, local(4, 8))]


def test_T_P5_06_end_after_start_sends_at_the_start_of_quiet_hours() -> None:
    # 05:30 is quiet; 08:00 would be after the 07:30 start → 21:00 the evening before
    assert reminder_schedule(local(4, 7, 30), local(2, 11), [120], QUIET) == [(120, local(3, 21))]


def test_T_P5_06_start_of_quiet_hours_already_past_sends_now() -> None:
    now = local(3, 22)
    assert reminder_schedule(local(4, 7, 30), now, [120], QUIET) == [(120, now)]


def test_T_P5_06_daytime_quiet_hours_and_no_quiet_hours() -> None:
    lunch = QuietHours(time(13, 0), time(15, 0), TZ)
    assert reminder_schedule(local(4, 18), local(2, 11), [240], lunch) == [(240, local(4, 15))]
    none = QuietHours(time(0, 0), time(0, 0), TZ)
    assert reminder_schedule(local(4, 10), local(2, 11), [300], none) == [(300, local(4, 5))]


def test_T_P5_06_in_quiet_hours_boundaries() -> None:
    assert in_quiet_hours(local(3, 21), QUIET)
    assert in_quiet_hours(local(4, 7, 59), QUIET)
    assert not in_quiet_hours(local(4, 8), QUIET)
    assert not in_quiet_hours(local(3, 20, 59), QUIET)


# Around both 2026 daylight-saving changes in Europe/Bucharest (hypothesis takes naive
# bounds; the values become UTC below).
_moments = st.one_of(
    st.datetimes(datetime(2026, 3, 27), datetime(2026, 4, 1)),  # noqa: DTZ001
    st.datetimes(datetime(2026, 10, 23), datetime(2026, 10, 28)),  # noqa: DTZ001
).map(lambda d: d.replace(second=0, microsecond=0, tzinfo=UTC))
_times = st.builds(time, st.integers(0, 23), st.sampled_from([0, 30]))


@given(
    start=_moments,
    lead=st.integers(0, 3 * 24 * 60),
    offset=st.integers(1, 2 * 24 * 60),
    quiet_start=_times,
    quiet_end=_times,
)
def test_T_P5_06_property_reminders_respect_quiet_hours_across_dst(
    start: datetime, lead: int, offset: int, quiet_start: time, quiet_end: time
) -> None:
    quiet = QuietHours(quiet_start, quiet_end, TZ)
    now = start - timedelta(minutes=lead)
    for _, send_at in reminder_schedule(start, now, [offset], quiet):
        assert now <= send_at <= start
        if send_at != now:
            wall = send_at.astimezone(TZ).time()
            inside = in_quiet_hours(send_at, quiet) and wall != quiet.start
            assert not inside, (send_at, quiet)
