"""T-P8-03: date phrases resolve to a range in the company time zone (fixed clock)."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from appointments.conversation.dates import resolve_range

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
