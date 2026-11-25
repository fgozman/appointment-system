from datetime import UTC, datetime, timedelta

import pytest

from appointments.ports.clock import Clock
from appointments.ports.random import RandomSource
from tests.fakes.clock import FakeClock
from tests.fakes.random import FakeRandomSource

FIXED = datetime(2025, 3, 30, 0, 30, tzinfo=UTC)


def test_T_P0_04_fake_clock_returns_fixed_time() -> None:
    clock = FakeClock(FIXED)
    assert clock.now() == FIXED
    assert clock.now() == FIXED


def test_T_P0_04_fake_clock_advances_on_demand() -> None:
    clock = FakeClock(FIXED)
    clock.advance(timedelta(minutes=90))
    assert clock.now() == FIXED + timedelta(minutes=90)
    clock.set(FIXED)
    assert clock.now() == FIXED


def test_T_P0_04_fake_clock_is_utc_and_rejects_naive_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FakeClock(datetime(2025, 1, 1))  # noqa: DTZ001
    clock = FakeClock(datetime(2025, 1, 1, 12, tzinfo=UTC))
    assert clock.now().tzinfo is UTC


def test_T_P0_04_fake_clock_rejects_moving_backwards() -> None:
    clock = FakeClock(FIXED)
    with pytest.raises(ValueError, match="negative"):
        clock.advance(timedelta(seconds=-1))


def test_T_P0_04_fake_clock_satisfies_clock_port() -> None:
    clock: Clock = FakeClock(FIXED)
    assert isinstance(clock, Clock)


def test_fake_random_source_is_deterministic_per_seed() -> None:
    a, b, c = FakeRandomSource(seed=1), FakeRandomSource(seed=1), FakeRandomSource(seed=2)
    assert [a.token(16), a.digits(6)] == [b.token(16), b.digits(6)]
    assert FakeRandomSource(seed=1).token(16) != c.token(16)


def test_fake_random_source_shapes() -> None:
    rnd: RandomSource = FakeRandomSource(seed=7)
    assert isinstance(rnd, RandomSource)
    token = rnd.token(12)
    assert len(token) == 12
    assert token.isalnum()
    digits = rnd.digits(6)
    assert len(digits) == 6
    assert digits.isdigit()
