"""T-P9-03 (unit): retention cutoffs (SPEC 14). Day periods are real time; month periods are
calendar months at the same company wall time, across daylight-saving changes."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given
from hypothesis import strategies as st

from appointments.domain.retention import DEFAULT_POLICY, cutoffs, platform_cutoff

TZ = ZoneInfo("Europe/Bucharest")


def test_T_P9_03_defaults_apply_for_missing_policy_fields() -> None:
    now = datetime(2028, 6, 1, 0, 0, tzinfo=UTC)
    limits = cutoffs({"messages_days": 7}, now, TZ)
    assert limits.transcripts == now - timedelta(days=7)
    assert limits.notifications == now - timedelta(days=90)
    assert limits.waitlist == now - timedelta(days=30)
    assert limits.appointments == datetime(2026, 6, 1, 3, 0, tzinfo=TZ)
    assert platform_cutoff(now) == datetime(2026, 6, 1, tzinfo=UTC)
    assert DEFAULT_POLICY["audit_months"] == 24


def test_T_P9_03_month_cutoff_clamps_the_day() -> None:
    now = datetime(2028, 3, 31, 9, 0, tzinfo=TZ)
    assert cutoffs({"audit_months": 1}, now, TZ).audit == datetime(2028, 2, 29, 9, 0, tzinfo=TZ)


@given(
    st.datetimes(
        min_value=datetime(2026, 1, 1),  # noqa: DTZ001 - hypothesis wants naive bounds
        max_value=datetime(2030, 12, 31),  # noqa: DTZ001
        timezones=st.just(UTC),
    ),
    st.integers(min_value=1, max_value=60),
    st.integers(min_value=1, max_value=400),
)
def test_T_P9_03_cutoffs_across_dst(now: datetime, months: int, days: int) -> None:
    policy = {"appointments_months": months, "messages_days": days}
    limits = cutoffs(policy, now, TZ)
    assert now - limits.transcripts == timedelta(days=days)  # real time
    local_now, local_cut = now.astimezone(TZ), limits.appointments.astimezone(TZ)
    assert (local_cut.hour, local_cut.minute) == (local_now.hour, local_now.minute)
    assert (local_now.year - local_cut.year) * 12 + local_now.month - local_cut.month == months
