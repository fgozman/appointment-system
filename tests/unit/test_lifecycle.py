import asyncio
import os
import signal
from types import FrameType

from appointments.lifecycle import DrainState, install_sigterm_drain


async def test_T_D_05_sigterm_starts_drain_then_calls_previous_handler() -> None:
    calls: list[int] = []

    def previous(sig: int, _frame: FrameType | None) -> None:
        calls.append(sig)

    original = signal.signal(signal.SIGTERM, previous)
    try:
        drain = DrainState()
        restore = install_sigterm_drain(drain, seconds=0.2)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.05)
        assert drain.draining
        assert calls == []
        await asyncio.sleep(0.3)
        assert calls == [signal.SIGTERM]
        restore()
        assert signal.getsignal(signal.SIGTERM) is previous
    finally:
        signal.signal(signal.SIGTERM, original)


async def test_T_D_05_second_sigterm_during_drain_exits_at_once() -> None:
    calls: list[int] = []
    original = signal.signal(signal.SIGTERM, lambda sig, _frame: calls.append(sig))
    try:
        drain = DrainState()
        restore = install_sigterm_drain(drain, seconds=30)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.05)
        assert calls == []
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.05)
        assert calls == [signal.SIGTERM]
        restore()
    finally:
        signal.signal(signal.SIGTERM, original)


async def test_no_signal_handling_outside_main_thread() -> None:
    before = signal.getsignal(signal.SIGTERM)

    def install_in_thread() -> None:
        install_sigterm_drain(DrainState(), seconds=1)()

    await asyncio.to_thread(install_in_thread)
    assert signal.getsignal(signal.SIGTERM) is before
