"""Conversation sessions (SPEC 10.2 Conversation, Flow A): start, turns, read, close.

A turn runs in three steps so no transaction stays open while a model thinks: (1) lock the
open session, mark the turn running (`turn_started_at`), count it and record the client's
message; (2) run the graph on the session's thread (nodes open their own short
transactions); (3) record the replies and the session's new status and end the turn. One
turn per session at a time: a message while a turn started less than `TURN_LEASE` ago is
409 `session_busy`. A failed turn is ended too, so the next message is taken; a crashed
process leaves the mark, which stops counting after `TURN_LEASE`. Transcripts never hold
sensitive field answers.
"""

import uuid
from collections.abc import Collection, Coroutine, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from sqlalchemy import TIMESTAMP, insert, literal, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.conversation.deps import Deps
from appointments.conversation.graph import Graph
from appointments.conversation.state import State, turn_input
from appointments.db.models import Client, Company, Message, Service, Session
from appointments.domain.clients import ClientContact
from appointments.errors import AppError, not_found
from appointments.observability.tracing import turn_span
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import booking, clients, company_settings, no_shows, notifications
from appointments.services.client_verification import client_for_token

SENSITIVE_PLACEHOLDER = "[sensitive]"
FINAL = ("closed", "handed_off", "expired")
NUMBERED_CHANNELS = ("whatsapp", "sms")
TURN_LEASE = timedelta(minutes=2)


@dataclass(frozen=True)
class StartRequest:
    channel: str
    contact: ClientContact
    client_name: str | None
    language: str | None = None
    first_message: str | None = None
    consents: tuple[str, ...] = ()
    preferred_channel: str | None = None
    client_token: str | None = None
    verified: bool = False  # the channel itself proves the contact (inbound WhatsApp/SMS)


@dataclass(frozen=True)
class TurnResult:
    session: dict[str, Any]
    state: State
    texts: list[str]
    time_zone: str


def _config(session: dict[str, Any]) -> RunnableConfig:
    return {"configurable": {"thread_id": session["graph_thread_id"]}}


class Conversations:
    def __init__(self, graph: Graph, deps: Deps) -> None:
        self._graph = graph
        self._deps = deps

    @property
    def checkpointer(self) -> Any:
        return self._graph.checkpointer

    @property
    def _now(self) -> datetime:
        return self._deps.clock.now()

    async def start(self, company_id: uuid.UUID, request: StartRequest) -> TurnResult:
        """Flow A 1-2: find or create the client, refuse a blocked one (BR-15), greet."""
        async with self._deps.database.tenant(company_id) as conn:
            client = await clients.find_or_create(
                conn, company_id, request.contact, request.client_name
            )
            verified = request.verified or await _token_verifies(
                conn, request.client_token, client["id"], self._now
            )
            no_shows.check_not_blocked(
                await no_shows.client_standing(conn, client["id"], self._now)
            )
            company = await company_settings.get_settings(conn)
            language = request.language or client["language"] or company["default_language"]
            await self._client_preferences(conn, company_id, client["id"], request, language)
            session = await self._insert_session(conn, company_id, client["id"], request, language)
            catalogue = await _catalogue(conn)
        greeting = self._greet(session, client["id"], company, verified, catalogue, request)
        return await self._ended_on_failure(company_id, session["id"], greeting)

    async def _greet(
        self,
        session: dict[str, Any],
        client_id: uuid.UUID,
        company: dict[str, Any],
        verified: bool,
        catalogue: dict[str, Any],
        request: StartRequest,
    ) -> TurnResult:
        company_id, language = session["company_id"], session["language"]
        base: dict[str, Any] = {
            "company_id": str(company_id),
            "session_id": str(session["id"]),
            "client_id": str(client_id),
            "channel": request.channel,
            "language": language,
            "status": "open",
            "language_fixed": request.language is not None,
            "company_languages": _languages(company),
            "verified": verified,
            "step": "intent",
            "booking_data": {},
            "unrecognised": 0,
            **catalogue,
        }
        state = await self._run(session, turn_input(event="start", **base))
        texts = list(state["texts"])
        transcript: list[tuple[str, str]] = [("assistant", t) for t in texts]
        if request.first_message:
            transcript.append(("client", request.first_message))
            state = await self._run(session, turn_input(inbound=request.first_message))
            texts += state["texts"]
            transcript += [("assistant", t) for t in state["texts"]]
        session = await self._finish(company_id, session["id"], state, transcript)
        return TurnResult(session, state, texts, company["time_zone"])

    async def _client_preferences(
        self,
        conn: AsyncConnection,
        company_id: uuid.UUID,
        client_id: uuid.UUID,
        request: StartRequest,
        language: str,
    ) -> None:
        """BR-13 (language on the client), BR-12 (consents given when starting)."""
        values: dict[str, Any] = {"language": language, "last_activity_at": self._now}
        if request.preferred_channel is not None:
            values["preferred_channel"] = request.preferred_channel
        await conn.execute(update(Client).where(Client.id == client_id).values(**values))
        await notifications.record_consents(
            conn, company_id, client_id, request.consents, "conversation", self._now
        )

    async def _insert_session(
        self,
        conn: AsyncConnection,
        company_id: uuid.UUID,
        client_id: uuid.UUID,
        request: StartRequest,
        language: str,
    ) -> dict[str, Any]:
        result = await conn.execute(
            insert(Session)
            .values(
                company_id=company_id,
                client_id=client_id,
                channel=request.channel,
                language=language,
                graph_thread_id=text("gen_random_uuid()::text"),
                started_at=self._now,
                last_activity_at=self._now,
                turn_started_at=self._now,  # the greeting is the first turn running
            )
            .returning(Session)
        )
        return dict(result.mappings().one())

    async def message(
        self,
        company_id: uuid.UUID,
        session_id: uuid.UUID,
        text_in: str | None,
        quick_reply_id: str | None,
    ) -> TurnResult:
        rejection: AppError | None = None
        async with self._deps.database.tenant(company_id) as conn:
            company = await company_settings.get_settings(conn)
            session = await _session(conn, session_id, lock=True)
            if _is_idle(session, company, self._now):
                await close_session(conn, session, "expired", self._now, self._deps.waitlist)
                rejection = _closed()  # the expiry is committed (A6)
            elif session["status"] != "open":
                raise _closed()
            elif _turn_running(session, self._now):
                raise AppError(409, "session_busy", "the previous message is still being answered")
            else:
                current = cast(State, (await self._graph.aget_state(_config(session))).values)
                if quick_reply_id is None and session["channel"] in NUMBERED_CHANNELS:
                    quick_reply_id = _numbered(current, text_in)
                    text_in = None if quick_reply_id else text_in
                _check_quick_reply(current, quick_reply_id)
                session = await self._count_turn(
                    conn, session, _transcribed(current, text_in, quick_reply_id)
                )
                catalogue = await _catalogue(conn)
        if rejection is not None:
            raise rejection
        values = turn_input(
            inbound=text_in,
            quick_reply=quick_reply_id,
            **catalogue,
            company_languages=_languages(company),
        )
        if session["turns"] >= company["max_turns_per_session"]:
            values |= {"event": "max_turns", "handoff_reason": "max_turns"}
        session, state = await self._ended_on_failure(
            company_id, session_id, self._answer(session, values)
        )
        return TurnResult(session, state, list(state["texts"]), company["time_zone"])

    async def _answer(
        self, session: dict[str, Any], values: dict[str, Any]
    ) -> tuple[dict[str, Any], State]:
        state = await self._run(session, values)
        transcript = [("assistant", t) for t in state["texts"]]
        return await self._finish(session["company_id"], session["id"], state, transcript), state

    async def _ended_on_failure[T](
        self, company_id: uuid.UUID, session_id: uuid.UUID, turn: Coroutine[Any, Any, T]
    ) -> T:
        """Runs steps (2)-(3). If they fail (a node error, a cancelled request), the turn is
        ended before the error propagates, so the session takes the next message."""
        try:
            return await turn
        except BaseException:
            async with self._deps.database.tenant(company_id) as conn:
                await conn.execute(
                    update(Session).where(Session.id == session_id).values(turn_started_at=None)
                )
            raise

    async def _count_turn(
        self, conn: AsyncConnection, session: dict[str, Any], client_text: str
    ) -> dict[str, Any]:
        """Step (1), under the session's row lock: a concurrent turn sees the new count."""
        now = self._now
        await conn.execute(
            insert(Message).values(
                company_id=session["company_id"],
                session_id=session["id"],
                role="client",
                content=client_text,
                created_at=now,
            )
        )
        result = await conn.execute(
            update(Session)
            .where(Session.id == session["id"])
            .values(turns=Session.turns + 1, last_activity_at=now, turn_started_at=now)
            .returning(Session)
        )
        return dict(result.mappings().one())

    async def _run(self, session: dict[str, Any], values: dict[str, Any]) -> State:
        with turn_span(
            self._deps.tracer,
            str(session["company_id"]),
            str(session["id"]),
            session["channel"],
            session.get("language"),
        ):
            result = await self._graph.ainvoke(
                cast(State, values), _config(session), context=self._deps
            )
        return cast(State, result)

    async def _finish(
        self,
        company_id: uuid.UUID,
        session_id: uuid.UUID,
        state: State,
        transcript: Sequence[tuple[str, str]],
    ) -> dict[str, Any]:
        now = self._now
        async with self._deps.database.tenant(company_id) as conn:
            for role, content in transcript:
                await conn.execute(
                    insert(Message).values(
                        company_id=company_id,
                        session_id=session_id,
                        role=role,
                        content=content,
                        created_at=now,
                    )
                )
            status = state.get("status") or "open"
            language = state.get("language")
            values: dict[str, Any] = {
                "status": status,
                "last_activity_at": now,
                "language": language,
                "turn_started_at": None,
            }
            await conn.execute(
                update(Client)
                .where(
                    Client.id == uuid.UUID(state["client_id"]),
                    Client.language.is_distinct_from(language),
                )
                .values(language=language, updated_at=now)
            )
            if status in FINAL:
                values["ended_at"] = now
            result = await conn.execute(
                update(Session).where(Session.id == session_id).values(**values).returning(Session)
            )
            return dict(result.mappings().one())

    async def get(
        self, company_id: uuid.UUID, session_id: uuid.UUID
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        async with self._deps.database.tenant(company_id) as conn:
            session = await _session(conn, session_id)
            query = (
                select(Message.role, Message.content, Message.created_at)
                .where(Message.session_id == session_id)
                .order_by(Message.created_at, Message.seq)
            )
            messages = [dict(r) for r in (await conn.execute(query)).mappings()]
        return session, messages

    async def close(self, company_id: uuid.UUID, session_id: uuid.UUID) -> dict[str, Any]:
        """Releases the session's holds; closing a finished session changes nothing."""
        async with self._deps.database.tenant(company_id) as conn:
            session = await _session(conn, session_id, lock=True)
            if session["status"] != "open":
                return session
            return await close_session(conn, session, "closed", self._now, self._deps.waitlist)


async def close_session(
    conn: AsyncConnection,
    session: dict[str, Any],
    status: str,
    now: datetime,
    waitlist: CapacityFreedHook,
) -> dict[str, Any]:
    await booking.release_session_holds(conn, session["id"], now, waitlist)
    result = await conn.execute(
        update(Session)
        .where(Session.id == session["id"])
        .values(status=status, ended_at=now, last_activity_at=now)
        .returning(Session)
    )
    return dict(result.mappings().one())


async def _session(
    conn: AsyncConnection, session_id: uuid.UUID, lock: bool = False
) -> dict[str, Any]:
    query = select(Session).where(Session.id == session_id)
    if lock:
        query = query.with_for_update()
    row = (await conn.execute(query)).mappings().one_or_none()
    if row is None:
        raise not_found()
    return dict(row)


async def _token_verifies(
    conn: AsyncConnection, token: str | None, client_id: uuid.UUID, now: datetime
) -> bool:
    """BR-07: a client token must belong to the session's client (else 401)."""
    if token is None:
        return False
    if await client_for_token(conn, token, now) != client_id:
        raise AppError(401, "unauthorized", "the X-Client-Token is not valid for this client")
    return True


def _languages(company: dict[str, Any]) -> dict[str, Any]:
    return {
        "default": company["default_language"],
        "supported": list(company["supported_languages"]),
        "pivot": list(company["pivot_languages"]),
    }


def _closed() -> AppError:
    return AppError(409, "session_closed", "the session is closed")


def _turn_running(session: dict[str, Any], now: datetime) -> bool:
    started: datetime | None = session["turn_started_at"]
    return started is not None and now < started + TURN_LEASE


def _is_idle(session: dict[str, Any], company: dict[str, Any], now: datetime) -> bool:
    idle = timedelta(minutes=company["session_idle_minutes"])
    last: datetime = session["last_activity_at"]
    return session["status"] == "open" and last + idle <= now


async def claim_idle(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    """A6 job: one open session idle for its company's `session_idle_minutes`, locked,
    skipping rows other workers hold."""
    idle_since = literal(now, TIMESTAMP(timezone=True)) - Company.session_idle_minutes * timedelta(
        minutes=1
    )
    query = (
        select(Session)
        .join(Company, Company.id == Session.company_id)
        .where(
            Session.status == "open",
            Session.last_activity_at <= idle_since,
            Session.id.not_in(skip),
        )
        .order_by(Session.last_activity_at, Session.id)
        .limit(1)
        .with_for_update(of=Session, skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def _catalogue(conn: AsyncConnection) -> dict[str, Any]:
    """Active services and their non-sensitive booking field keys (what `understand_message`
    may extract; sensitive fields are always asked directly)."""
    query = (
        select(Service.id, Service.name, Service.required_fields)
        .where(Service.active.is_(True))
        .order_by(Service.name)
    )
    rows = list(await conn.execute(query))
    keys = {f["key"] for r in rows for f in r.required_fields or [] if not f.get("sensitive")}
    return {
        "services": [{"id": str(r.id), "name": r.name} for r in rows],
        "field_keys": sorted(keys),
    }


def _numbered(state: State, text_in: str | None) -> str | None:
    """On WhatsApp/SMS quick replies are listed by number; `2` picks the second one."""
    offered = (state.get("prompt") or {}).get("quick_replies", [])
    answer = (text_in or "").strip().rstrip(".")
    if answer.isdigit() and 1 <= int(answer) <= len(offered):
        return offered[int(answer) - 1]["id"]
    return None


def _check_quick_reply(state: State, quick_reply_id: str | None) -> None:
    if quick_reply_id is None:
        return
    offered = {q["id"] for q in (state.get("prompt") or {}).get("quick_replies", [])}
    if quick_reply_id not in offered:
        raise AppError(422, "invalid_request", "quick_reply_id was not offered")


def _transcribed(state: State, text_in: str | None, quick_reply_id: str | None) -> str:
    if quick_reply_id is not None:
        return f"[{quick_reply_id}]"
    if state.get("step") == "ask_field" and state.get("asking_sensitive"):
        return SENSITIVE_PLACEHOLDER
    return text_in or ""
