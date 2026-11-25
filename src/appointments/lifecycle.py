"""Process lifecycle: draining before shutdown (DEPLOYMENT.md 10).

On SIGTERM, `/ready` reports 503 for the drain period so the load balancer stops
routing here; then the server's own handler runs and in-flight requests finish.
"""

import asyncio
import logging
import signal
import threading
from collections.abc import Callable
from types import FrameType

logger = logging.getLogger(__name__)


class DrainState:
    def __init__(self) -> None:
        self._draining = False

    @property
    def draining(self) -> bool:
        return self._draining

    def start(self) -> None:
        if not self._draining:
            self._draining = True
            logger.info("draining started")


# One per process: the SIGTERM handler and the app share it.
PROCESS_DRAIN = DrainState()


def install_sigterm_drain(drain: DrainState, seconds: float) -> Callable[[], None]:
    """Delay the current SIGTERM handler by `seconds` while draining.

    Call from the serving event loop; returns a function restoring the previous handler.
    Signals can only be handled on the main thread, so elsewhere this does nothing.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGTERM)

    def call_previous(sig: int, frame: FrameType | None) -> None:
        if callable(previous):
            previous(sig, frame)
        else:
            signal.signal(signal.SIGTERM, previous)
            signal.raise_signal(sig)

    def on_sigterm(sig: int, frame: FrameType | None) -> None:
        if drain.draining:
            call_previous(sig, frame)  # a second SIGTERM stops waiting
            return
        drain.start()
        loop.call_soon_threadsafe(loop.call_later, seconds, call_previous, sig, frame)

    signal.signal(signal.SIGTERM, on_sigterm)

    def restore() -> None:
        if signal.getsignal(signal.SIGTERM) is on_sigterm:
            signal.signal(signal.SIGTERM, previous)

    return restore
