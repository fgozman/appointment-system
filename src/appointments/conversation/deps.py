"""What graph nodes may use (SPEC 12.1: each node is `(state, deps) -> state_update`).

Nodes open their own short tenant transactions; model calls happen outside them. Language
models only return structured output: every write goes through the services the API uses.
"""

import uuid
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import cast

from opentelemetry.trace import Tracer
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.conversation.redaction import RedactingModels
from appointments.conversation.state import State
from appointments.db.database import Database
from appointments.db.tenancy import Actor, Channel
from appointments.observability.tracing import NO_OP_TRACER
from appointments.ports.chat_model import ChatModelFactory
from appointments.ports.clock import Clock
from appointments.ports.language import LanguageDetector
from appointments.ports.random import RandomSource
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services.notices import Notices


@dataclass(frozen=True)
class Deps:
    database: Database
    clock: Clock
    random: RandomSource
    notices: Notices
    waitlist: CapacityFreedHook
    models: ChatModelFactory
    detector: LanguageDetector
    tracer: Tracer = field(default=NO_OP_TRACER)

    def models_for(self, state: State) -> ChatModelFactory:
        """The models with the session's sensitive values and codes masked (T-P8-14)."""
        data = state.get("booking_data") or {}
        secrets = [str(data[k]) for k in state.get("sensitive_keys", []) if data.get(k)]
        return RedactingModels(self.models, secrets)

    def tenant(self, state: State) -> AbstractAsyncContextManager[AsyncConnection]:
        """A transaction in the session's company, acting as its client (audit actor)."""
        actor = Actor("client", state["client_id"], cast(Channel, state["channel"]))
        return self.database.tenant(uuid.UUID(state["company_id"]), actor)
