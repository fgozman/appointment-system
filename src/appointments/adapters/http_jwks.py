"""JWKS over HTTP with caching (SPEC 10.4 check 2).

Keys are cached for 10 minutes. An unknown `kid` triggers a refetch, at most once a
minute, so a flood of forged key ids cannot hammer the identity provider. When the
identity provider is unreachable, the cached keys stay in use.
"""

import asyncio
import logging
from datetime import datetime, timedelta

import httpx
from jwt import PyJWK, PyJWKSet
from jwt.exceptions import PyJWKError, PyJWKSetError

from appointments.ports.clock import Clock

logger = logging.getLogger(__name__)

CACHE_TTL = timedelta(minutes=10)
MIN_REFETCH_INTERVAL = timedelta(minutes=1)


class HttpJwksSource:
    def __init__(self, http: httpx.AsyncClient, url: str, clock: Clock) -> None:
        self._http = http
        self._url = url
        self._clock = clock
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: datetime | None = None
        self._lock = asyncio.Lock()

    async def get_signing_key(self, kid: str) -> PyJWK | None:
        async with self._lock:
            now = self._clock.now()
            if self._due(now, kid):
                await self._refresh(now)
            return self._keys.get(kid)

    def _due(self, now: datetime, kid: str) -> bool:
        if self._fetched_at is None:
            return True
        age = now - self._fetched_at
        return age >= CACHE_TTL or (kid not in self._keys and age >= MIN_REFETCH_INTERVAL)

    async def _refresh(self, now: datetime) -> None:
        self._fetched_at = now  # failed attempts count too, for the rate limit
        try:
            response = await self._http.get(self._url, timeout=5.0)
            response.raise_for_status()
            key_set = PyJWKSet.from_dict(response.json())
        except (httpx.HTTPError, ValueError, PyJWKError, PyJWKSetError) as exc:
            logger.warning(
                "jwks fetch failed", extra={"url": self._url, "error": type(exc).__name__}
            )
            return
        self._keys = {
            key.key_id: key
            for key in key_set.keys
            if key.key_id and key.public_key_use in (None, "sig")
        }
