"""Per-transaction tenancy and actor settings read by RLS policies and audit triggers."""

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

ActorType = Literal["client", "company_user", "api_key", "system"]
Channel = Literal["whatsapp", "sms", "email", "chat", "api"]


@dataclass(frozen=True)
class Actor:
    type: ActorType
    id: str | None = None
    channel: Channel | None = None


SYSTEM = Actor(type="system")

_SET_CONTEXT = text(
    "SELECT set_config('app.company_id', :company_id, true), "
    "set_config('app.actor_type', :actor_type, true), "
    "set_config('app.actor_id', :actor_id, true), "
    "set_config('app.channel', :channel, true)"
)


async def apply_tenant_context(
    conn: AsyncConnection, company_id: uuid.UUID, actor: Actor = SYSTEM
) -> None:
    """Equivalent of `SET LOCAL app.company_id = ...` (and actor settings) for this transaction.

    Must run inside a transaction; the settings vanish at commit or rollback.
    """
    await conn.execute(
        _SET_CONTEXT,
        {
            "company_id": str(company_id),
            "actor_type": actor.type,
            "actor_id": actor.id or "",
            "channel": actor.channel or "",
        },
    )
