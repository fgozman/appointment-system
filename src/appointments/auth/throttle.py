"""In-process counters on the injected clock: per-key rate limits (SPEC 10.1, T-P2-40) and
repeated authentication failures per source (BR-24). Each API process counts on its own;
the edge adds per-IP limits (DEPLOYMENT.md 10).

Both tables hold at most `MAX_TRACKED` entries, kept oldest first. A full table first drops
entries that no longer count (past windows, failures outside the window); it never forgets
a live rate-limit counter, so flooding it with new keys cannot reset anyone's limit: a new
key that does not fit is refused until the window resets."""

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
        retry_after = max(1, math.ceil((start + self._window - now).total_seconds()))
        window_start, count = self._counts.pop(key, (start, 0))
        if window_start != start:
            count = 0
        self._drop_past_windows(start)
        if len(self._counts) >= MAX_TRACKED:
            return retry_after
        self._counts[key] = (start, count + 1)  # (re)inserted last: oldest windows first
        return None if count + 1 <= limit else retry_after

    def _drop_past_windows(self, start: datetime) -> None:
        while self._counts:
            oldest = next(iter(self._counts))
            if self._counts[oldest][0] == start:
                return
            del self._counts[oldest]


class FailureTracker:
    """Reports a source once it reaches `threshold` failures within `window`."""

    def __init__(self, clock: Clock, threshold: int, window: timedelta) -> None:
        self._clock = clock
        self.threshold = threshold
        self.window = window
        self._failures: dict[str, deque[datetime]] = {}

    def failed(self, source: str) -> bool:
        now = self._clock.now()
        times = self._failures.pop(source, deque())
        self._make_room(now)
        self._failures[source] = times  # (re)inserted last: least recently failed first
        times.append(now)
        while times and now - times[0] >= self.window:
            times.popleft()
        if len(times) >= self.threshold:
            del self._failures[source]
            return True
        return False

    def _make_room(self, now: datetime) -> None:
        """Drops sources whose failures all fell out of the window, then, if still full,
        the least recently failed ones."""
        while self._failures:
            oldest = next(iter(self._failures))
            stale = now - self._failures[oldest][-1] >= self.window
            if not stale and len(self._failures) < MAX_TRACKED:
                return
            del self._failures[oldest]
