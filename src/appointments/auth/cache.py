"""A small time-to-live cache on the injected clock (status checks, SPEC 10.4 check 9)."""

from datetime import datetime, timedelta

from appointments.ports.clock import Clock

MAX_ENTRIES = 10_000


class TtlCache[K, V]:
    def __init__(self, clock: Clock, ttl: timedelta) -> None:
        self._clock = clock
        self._ttl = ttl
        self._entries: dict[K, tuple[datetime, V]] = {}

    def get(self, key: K) -> V | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        stored_at, value = entry
        if self._clock.now() - stored_at >= self._ttl:
            del self._entries[key]
            return None
        return value

    def put(self, key: K, value: V) -> None:
        if len(self._entries) >= MAX_ENTRIES:
            self._entries.clear()
        self._entries[key] = (self._clock.now(), value)
