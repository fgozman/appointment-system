"""In-process counters on the injected clock: per-key rate limits (SPEC 10.1, T-P2-40) and
repeated authentication failures per source (BR-24). Each API process counts on its own;
the edge adds per-IP limits (DEPLOYMENT.md 10)."""

import math
from collections import deque
from datetime import datetime, timedelta

from appointments.ports.clock import Clock

MAX_TRACKED = 10_000


class FixedWindowRateLimiter:
    def __init__(self, clock: Clock, window: timedelta = timedelta(minutes=1)) -> None:
        self._clock = clock
        self._window = window
        self._counts: dict[str, tuple[datetime, int]] = {}

    def hit(self, key: str, limit: int) -> int | None:
        """Count one request; None if allowed, else seconds until the window resets."""
        now = self._clock.now()
        start = datetime.fromtimestamp(
            now.timestamp() // self._window.total_seconds() * self._window.total_seconds(),
            now.tzinfo,
        )
        window_start, count = self._counts.get(key, (start, 0))
        if window_start != start:
            count = 0
        if len(self._counts) >= MAX_TRACKED and key not in self._counts:
            self._counts.clear()
        self._counts[key] = (start, count + 1)
        if count + 1 <= limit:
            return None
        return max(1, math.ceil((start + self._window - now).total_seconds()))


class FailureTracker:
    """Reports a source once it reaches `threshold` failures within `window`."""

    def __init__(self, clock: Clock, threshold: int, window: timedelta) -> None:
        self._clock = clock
        self.threshold = threshold
        self.window = window
        self._failures: dict[str, deque[datetime]] = {}

    def failed(self, source: str) -> bool:
        now = self._clock.now()
        if len(self._failures) >= MAX_TRACKED and source not in self._failures:
            self._failures.clear()
        times = self._failures.setdefault(source, deque())
        times.append(now)
        while times and now - times[0] >= self.window:
            times.popleft()
        if len(times) >= self.threshold:
            del self._failures[source]
            return True
        return False
