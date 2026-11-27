"""No-show evaluation (BR-15, SPEC 7 no-show policy; Phase 6 T-P6-05 .. T-P6-07)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given
from hypothesis import strategies as st

from appointments.domain import no_shows
from appointments.domain.booking import Restriction
from appointments.domain.no_shows import Mark

TZ = ZoneInfo("Europe/Bucharest")
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
POLICY = {
    "counts_late_cancellation": False,
    "window_months": 12,
    "actions": [
        {"count": 1, "action": "warn"},
        {"count": 2, "action": "limit_active", "limit": 1},
        {"count": 4, "action": "block"},
    ],
    "prepaid_exempt": True,
}


def no_show(days_ago: float, **values: object) -> Mark:
    return Mark(start=NOW - timedelta(days=days_ago), status="no_show", **values)  # type: ignore[arg-type]


def late_cancel(days_ago: float, minutes_before: int, reason: str = "client_request") -> Mark:
    start = NOW - timedelta(days=days_ago)
    return Mark(
        start=start,
        status="cancelled",
        cancel_reason=reason,
        cancelled_at=start - timedelta(minutes=minutes_before),
        cutoff_minutes=120,
    )


def standing(
    marks: list[Mark], policy: dict[str, object] | None = None, **kw: object
) -> no_shows.Standing:
    return no_shows.standing(marks, policy or POLICY, NOW, TZ, **kw)  # type: ignore[arg-type]


# --- T-P6-05: counting --------------------------------------------------------------------


def test_T_P6_05_counts_no_shows_inside_the_window_only() -> None:
    marks = [no_show(10), no_show(200), no_show(366)]  # the last is > 12 months ago
    assert standing(marks).count == 2


def test_T_P6_05_window_is_calendar_months_in_company_time() -> None:
    # 2 Mar 2025 11:00 local is exactly 12 months before NOW (2 Mar 2026 11:00 local)
    edge = datetime(2025, 3, 2, 11, 0, tzinfo=TZ)
    assert standing([Mark(start=edge, status="no_show")]).count == 0
    assert standing([Mark(start=edge + timedelta(seconds=1), status="no_show")]).count == 1


def test_T_P6_05_prepaid_no_shows_exempt_when_policy_says_so() -> None:
    marks = [no_show(5, prepaid=True), no_show(6)]
    assert standing(marks).count == 1
    assert standing(marks, POLICY | {"prepaid_exempt": False}).count == 2


def test_T_P6_05_excused_no_shows_do_not_count() -> None:
    assert standing([no_show(5, excused=True), no_show(6)]).count == 1


def test_T_P6_05_late_cancellations_count_only_when_enabled() -> None:
    late = late_cancel(3, minutes_before=60)  # inside the 120-minute cutoff
    early = late_cancel(3, minutes_before=600)
    enabled = POLICY | {"counts_late_cancellation": True}

    assert standing([late]).count == 0
    assert standing([late], enabled).count == 1
    assert standing([early], enabled).count == 0
    assert standing([late_cancel(3, 60, "staff_request")], enabled).count == 1
    assert standing([late_cancel(3, 60, "auto_deadline")], enabled).count == 0
    assert standing([late_cancel(3, 60, "rescheduled")], enabled).count == 0


def test_T_P6_05_marks_recorded_before_a_staff_clearing_do_not_count() -> None:
    cleared = NOW - timedelta(days=5)
    marks = [no_show(10), no_show(2), no_show(8, marked_at=cleared + timedelta(seconds=1))]
    assert standing(marks, cleared_at=cleared).count == 2
    assert standing([no_show(8, marked_at=cleared)], cleared_at=cleared).count == 0


# --- T-P6-06: actions by count ------------------------------------------------------------


def test_T_P6_06_actions_by_count() -> None:
    assert standing([]).action is None
    one = standing([no_show(1)])
    assert (one.action, one.limit) == ("warn", None)
    two = standing([no_show(1), no_show(2)])
    assert (two.action, two.limit) == ("limit_active", 1)
    three = standing([no_show(d) for d in (1, 2, 3)])
    assert three.action == "limit_active"
    four = standing([no_show(d) for d in (1, 2, 3, 4)])
    assert four.action == "block"


def test_T_P6_06_only_limit_and_block_restrict_booking() -> None:
    assert no_shows.restriction(standing([no_show(1)])) is None
    assert no_shows.restriction(standing([no_show(1), no_show(2)])) == Restriction(
        "limit_active", 1
    )
    four = standing([no_show(d) for d in (1, 2, 3, 4)])
    assert no_shows.restriction(four) == Restriction("block", None)


def test_T_P6_06_instructions_come_from_the_policy() -> None:
    policy = POLICY | {"restricted_client_instructions": "Call us on 021 000 0000."}
    assert standing([], policy).instructions == "Call us on 021 000 0000."
    assert standing([]).instructions is None


# --- T-P6-07: lifting ---------------------------------------------------------------------


def test_T_P6_07_until_is_when_the_count_drops_below_the_threshold() -> None:
    # four no-shows: the block lifts when the oldest one leaves the window
    marks = [no_show(d) for d in (300, 200, 100, 10)]
    result = standing(marks)
    oldest_local = (NOW - timedelta(days=300)).astimezone(TZ)
    assert result.action == "block"
    assert result.until == oldest_local.replace(year=oldest_local.year + 1)


def test_T_P6_07_restriction_lifts_as_the_clock_advances() -> None:
    marks = [no_show(d) for d in (300, 200, 100, 10)]
    until = standing(marks).until
    assert until is not None
    later = no_shows.standing(marks, POLICY, until, TZ)
    assert (later.count, later.action) == (3, "limit_active")
    just_before = no_shows.standing(marks, POLICY, until - timedelta(seconds=1), TZ)
    assert just_before.action == "block"


def test_T_P6_07_add_months_clamps_to_the_month_end() -> None:
    start = datetime(2026, 1, 31, 10, 0, tzinfo=TZ)
    assert no_shows.add_months(start, 1, TZ) == datetime(2026, 2, 28, 10, 0, tzinfo=TZ)


@given(
    st.datetimes(
        min_value=datetime(2025, 1, 1),  # noqa: DTZ001 - hypothesis wants naive bounds
        max_value=datetime(2027, 12, 31),  # noqa: DTZ001
        timezones=st.just(UTC),
    ),
    st.integers(min_value=1, max_value=24),
)
def test_T_P6_07_property_window_keeps_local_wall_time_across_dst(
    start: datetime, months: int
) -> None:
    """A no-show counts until the same local wall time `window_months` later, DST or not."""
    mark = Mark(start=start, status="no_show")
    policy = POLICY | {"window_months": months}
    drop = no_shows.add_months(start, months, TZ)
    assert no_shows.standing([mark], policy, drop - timedelta(seconds=1), TZ).count == 1
    assert no_shows.standing([mark], policy, drop, TZ).count == 0
    local_start, local_drop = start.astimezone(TZ), drop.astimezone(TZ)
    assert (local_drop.hour, local_drop.minute) == (local_start.hour, local_start.minute) or (
        local_drop.dst() != local_start.dst()  # a wall time in the spring-forward gap
    )
