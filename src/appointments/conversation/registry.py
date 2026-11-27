"""Model registry (SPEC 12.3): per node, the company's row overrides the global row; rows are
cached per company for 60 s, so a registry change applies within a minute."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select

from appointments.db.database import Database
from appointments.db.models import ModelAssignment
from appointments.ports.clock import Clock

CACHE_TTL = timedelta(seconds=60)


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    base_url: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    timeout_ms: int | None = None
    fallback_model: str | None = None
    escalation_model: str | None = None


class ModelRegistry:
    def __init__(self, database: Database, clock: Clock, ttl: timedelta = CACHE_TTL) -> None:
        self._database = database
        self._clock = clock
        self._ttl = ttl
        self._cache: dict[uuid.UUID, tuple[datetime, dict[str, ModelSpec]]] = {}

    async def resolve(self, node: str, company_id: uuid.UUID) -> ModelSpec | None:
        return (await self._effective(company_id)).get(node)

    async def _effective(self, company_id: uuid.UUID) -> dict[str, ModelSpec]:
        now = self._clock.now()
        cached = self._cache.get(company_id)
        if cached is not None and now - cached[0] < self._ttl:
            return cached[1]
        effective = await self._load(company_id)
        self._cache[company_id] = (now, effective)
        return effective

    async def _load(self, company_id: uuid.UUID) -> dict[str, ModelSpec]:
        query = select(ModelAssignment).where(
            or_(ModelAssignment.company_id.is_(None), ModelAssignment.company_id == company_id)
        )
        async with self._database.tenant(company_id) as conn:
            rows = list((await conn.execute(query)).mappings())
        effective: dict[str, ModelSpec] = {}
        for row in sorted(rows, key=lambda r: r["company_id"] is not None):
            effective[row["node"]] = ModelSpec(  # company rows sort last and win
                provider=row["provider"],
                model=row["model"],
                base_url=row["base_url"],
                temperature=None if row["temperature"] is None else float(row["temperature"]),
                max_tokens=row["max_tokens"],
                timeout_ms=row["timeout_ms"],
                fallback_model=row["fallback_model"],
                escalation_model=row["escalation_model"],
            )
        return effective
