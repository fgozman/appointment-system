"""Counter bounds of the in-process throttles (SPEC 10.1, BR-24, client verification codes):
a full table never forgets a live counter, so flooding it cannot reset someone's limit."""

from datetime import UTC, datetime, timedelta

import pytest

from appointments.auth import throttle
from appointments.auth.throttle import FailureTracker, FixedWindowRateLimiter
from tests.fakes.clock import FakeClock

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TEN_MINUTES = timedelta(minutes=10)


@pytest.fixture(autouse=True)
def small_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(throttle, "MAX_TRACKED", 3)


def test_T_P2_40_full_limiter_keeps_live_counters_and_refuses_new_keys() -> None:
    clock = FakeClock(NOW)
    limiter = FixedWindowRateLimiter(clock, TEN_MINUTES)
    assert limiter.hit("victim", 1) is None
    assert limiter.hit("victim", 1) is not None
    assert limiter.hit("filler-1", 1) is None
    assert limiter.hit("filler-2", 1) is None

    assert limiter.hit("filler-3", 1) == 600  # full of live counters: refused until reset
    assert limiter.hit("victim", 1) is not None  # the victim's limit survived


def test_T_P2_40_full_limiter_drops_counters_of_past_windows() -> None:
    clock = FakeClock(NOW)
    limiter = FixedWindowRateLimiter(clock, TEN_MINUTES)
    for key in ("a", "b", "c"):
        assert limiter.hit(key, 1) is None
    clock.advance(TEN_MINUTES)
    assert limiter.hit("c", 1) is None  # new window for c

    assert limiter.hit("d", 1) is None  # a and b were from the past window
    assert limiter.hit("e", 1) is None
    assert limiter.hit("c", 1) is not None
    assert limiter.hit("f", 1) is not None  # c, d, e are live


def test_BR24_full_tracker_drops_stale_sources_before_live_ones() -> None:
    clock = FakeClock(NOW)
    tracker = FailureTracker(clock, threshold=2, window=TEN_MINUTES)
    tracker.failed("stale")
    clock.advance(TEN_MINUTES)
    tracker.failed("attacker")
    tracker.failed("other")

    tracker.failed("new")  # full: the stale source goes, the live ones stay

    assert tracker.failed("attacker") is True


def test_BR24_full_tracker_of_live_sources_evicts_the_least_recently_failed() -> None:
    clock = FakeClock(NOW)
    tracker = FailureTracker(clock, threshold=2, window=TEN_MINUTES)
    for source in ("a", "b", "c"):
        tracker.failed(source)
        clock.advance(timedelta(seconds=1))
    tracker.failed("a")  # reported; a is forgotten
    tracker.failed("b")  # reported; b is forgotten
    tracker.failed("d")
    tracker.failed("e")

    tracker.failed("f")  # full of c, d, e: c failed longest ago

    assert tracker.failed("d") is True
    assert tracker.failed("c") is False  # counted afresh
