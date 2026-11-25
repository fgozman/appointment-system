from datetime import UTC

from appointments.adapters.system_clock import SystemClock
from appointments.adapters.system_random import SystemRandomSource
from appointments.ports.clock import Clock
from appointments.ports.random import RandomSource


def test_system_clock_is_utc() -> None:
    clock: Clock = SystemClock()
    assert clock.now().tzinfo is UTC


def test_system_random_source_shapes() -> None:
    rnd: RandomSource = SystemRandomSource()
    assert len(rnd.token(30)) == 30
    assert rnd.token(30).isalnum()
    assert rnd.digits(6).isdigit()
    assert len(rnd.digits(6)) == 6
