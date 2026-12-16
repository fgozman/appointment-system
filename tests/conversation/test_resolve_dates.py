"""T-P8-03: date phrases resolve to a range in the company time zone (fixed clock)."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from appointments.conversation.dates import resolve_range, resolve_wanted

TZ = ZoneInfo("Europe/Bucharest")
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)  # Monday 11:00 in Bucharest


def local(day: date, hh: int) -> datetime:
    return datetime.combine(day, time(hh), TZ)


@pytest.mark.parametrize("phrase", ["mâine după-amiază", "maine dupa-amiaza", "tomorrow afternoon"])
def test_T_P8_03_tomorrow_afternoon_in_romanian_and_english(phrase: str) -> None:
    found = resolve_range(phrase, None, NOW, TZ)
    assert found == (local(date(2026, 3, 3), 12), local(date(2026, 3, 3), 17))


def test_T_P8_03_part_of_day_given_separately() -> None:
    found = resolve_range("mâine", "morning", NOW, TZ)
    assert found == (local(date(2026, 3, 3), 0), local(date(2026, 3, 3), 12))


@pytest.mark.parametrize(
    ("phrase", "day"),
    [
        ("vineri seara", date(2026, 3, 6)),
        ("friday evening", date(2026, 3, 6)),
        ("poimâine seara", date(2026, 3, 4)),
        ("astăzi seara", date(2026, 3, 2)),
        ("pe 5 martie seara", date(2026, 3, 5)),
    ],
)
def test_T_P8_03_evening_runs_to_midnight(phrase: str, day: date) -> None:
    found = resolve_range(phrase, None, NOW, TZ)
    assert found == (local(day, 17), datetime.combine(day + timedelta(days=1), time(0), TZ))


def test_T_P8_03_a_day_without_part_of_day_is_the_whole_local_day() -> None:
    found = resolve_range("joi", None, NOW, TZ)
    assert found == (local(date(2026, 3, 5), 0), local(date(2026, 3, 6), 0))


@pytest.mark.parametrize("phrase", [None, "", "whenever you like", "când vreți"])
def test_T_P8_03_no_or_unknown_date_gives_no_range(phrase: str | None) -> None:
    assert resolve_range(phrase, None, NOW, TZ) is None


def test_T_P8_03_part_of_day_alone_means_today() -> None:
    found = resolve_range(None, "evening", NOW, TZ)
    assert found == (local(date(2026, 3, 2), 17), local(date(2026, 3, 3), 0))


@settings(max_examples=60, deadline=None)
@given(
    # Hypothesis takes naive bounds and adds the zone itself.
    st.datetimes(
        min_value=datetime(2026, 3, 27),  # noqa: DTZ001
        max_value=datetime(2026, 3, 30),  # noqa: DTZ001
        timezones=st.just(UTC),
    )
    | st.datetimes(
        min_value=datetime(2026, 10, 23),  # noqa: DTZ001
        max_value=datetime(2026, 10, 26),  # noqa: DTZ001
        timezones=st.just(UTC),
    )
)
def test_T_P8_03_tomorrow_afternoon_across_daylight_saving(now: datetime) -> None:
    tomorrow = now.astimezone(TZ).date() + timedelta(days=1)
    found = resolve_range("mâine după-amiază", None, now, TZ)
    assert found is not None
    start, end = found
    assert start.astimezone(TZ).replace(tzinfo=None) == datetime.combine(tomorrow, time(12))
    assert end.astimezone(TZ).replace(tzinfo=None) == datetime.combine(tomorrow, time(17))
    assert end - start == timedelta(hours=5)


# --- Day-first dates and a clock time (the client types day, hour and minutes) ---------------


@pytest.mark.parametrize(
    ("phrase", "day"),
    [
        ("12/03", date(2026, 3, 12)),
        ("12.03", date(2026, 3, 12)),
        ("12-03", date(2026, 3, 12)),
        ("12.03.2026", date(2026, 3, 12)),
        ("12/03/2026", date(2026, 3, 12)),
        ("3/3", date(2026, 3, 3)),
    ],
)
def test_T_P8_03_numeric_dates_are_day_first(phrase: str, day: date) -> None:
    found = resolve_range(phrase, None, NOW, TZ)
    assert found == (local(day, 0), local(day + timedelta(days=1), 0))


@pytest.mark.parametrize(
    ("phrase", "day", "hh", "mm"),
    [
        ("3/3 10:30", date(2026, 3, 3), 10, 30),
        ("12.03 la 10:30", date(2026, 3, 12), 10, 30),
        ("12.03.2026 ora 9.15", date(2026, 3, 12), 9, 15),
        ("12 at 10:30", date(2026, 3, 12), 10, 30),
        ("tomorrow at 9:30", date(2026, 3, 3), 9, 30),
        ("mâine la 10 și 30", date(2026, 3, 3), 10, 30),
        ("marți ora 11 si 30 de minute", date(2026, 3, 3), 11, 30),
        ("Tuesday 10h30", date(2026, 3, 3), 10, 30),
        ("tuesday at 2:30 pm", date(2026, 3, 3), 14, 30),
        ("marți la 14", date(2026, 3, 3), 14, 0),
        ("pe 5 martie la 10:00", date(2026, 3, 5), 10, 0),
    ],
)
def test_T_P8_03_a_clock_time_gives_the_wanted_start_on_that_day(
    phrase: str, day: date, hh: int, mm: int
) -> None:
    found = resolve_wanted(phrase, None, None, NOW, TZ)
    assert found is not None
    assert (found.start, found.end) == (local(day, 0), local(day + timedelta(days=1), 0))
    assert found.at == datetime.combine(day, time(hh, mm), TZ)


def test_T_P8_03_a_number_after_la_before_a_month_is_the_day_not_the_hour() -> None:
    found = resolve_wanted("la 5 martie", None, None, NOW, TZ)
    assert found is not None
    assert (found.start, found.at) == (local(date(2026, 3, 5), 0), None)


def test_T_P8_03_time_given_separately_by_the_model() -> None:
    found = resolve_wanted("marți", None, "10:30", NOW, TZ)
    assert found is not None
    assert found.at == local(date(2026, 3, 3), 10).replace(minute=30)


def test_T_P8_03_time_alone_is_on_the_given_day_else_today() -> None:
    on_day = resolve_wanted(None, None, "10:30", NOW, TZ, day=date(2026, 3, 3))
    assert on_day is not None
    assert on_day.at == datetime.combine(date(2026, 3, 3), time(10, 30), TZ)
    today = resolve_wanted("la 15:00", None, None, NOW, TZ)
    assert today is not None
    assert today.at == datetime.combine(date(2026, 3, 2), time(15), TZ)


def test_T_P8_03_evening_hour_without_pm_is_read_in_the_evening() -> None:
    found = resolve_wanted("vineri seara la 7", None, None, NOW, TZ)
    assert found is not None
    assert found.at == datetime.combine(date(2026, 3, 6), time(19), TZ)


def test_T_P8_03_midnight_am_and_an_impossible_time() -> None:
    midnight = resolve_wanted("tuesday 12 am", None, None, NOW, TZ)
    assert midnight is not None
    assert midnight.at == local(date(2026, 3, 3), 0)
    impossible = resolve_wanted("tuesday 25:70", None, None, NOW, TZ)
    assert impossible is not None
    assert (impossible.start, impossible.at) == (local(date(2026, 3, 3), 0), None)


@pytest.mark.parametrize(
    "phrase", ["2 martie", "2 March", "March 2", "02/03", "2.03", "on 2 march"]
)
def test_T_P8_03_todays_date_typed_is_today_not_next_year(phrase: str) -> None:
    found = resolve_range(phrase, None, NOW, TZ)
    assert found == (local(date(2026, 3, 2), 0), local(date(2026, 3, 3), 0))


def test_T_P8_03_todays_date_with_hour_and_minutes_in_words() -> None:
    now = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)  # 13:00 in Bucharest
    found = resolve_wanted("16 December hour 16 and 30 minutes", None, None, now, TZ)
    assert found is not None
    assert found.at == datetime.combine(date(2026, 12, 16), time(16, 30), TZ)


@pytest.mark.parametrize(
    ("phrase", "day"),
    [
        ("2 martie 2027", date(2027, 3, 2)),
        ("02/03/2027", date(2027, 3, 2)),
        ("1 martie", date(2027, 3, 1)),
    ],
)
def test_T_P8_03_an_explicit_year_or_a_past_day_is_still_read_as_said(
    phrase: str, day: date
) -> None:
    found = resolve_range(phrase, None, NOW, TZ)
    assert found == (local(day, 0), local(day + timedelta(days=1), 0))
