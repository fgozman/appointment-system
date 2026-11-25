"""One-time codes and client tokens (BR-07).

A code is 6 digits, valid 10 minutes, at most 5 attempts, used once; a right code returns a
client token (`ctk_…`, valid 60 minutes) for `X-Client-Token`. Requests get the same answer
whether or not the client exists. Codes, tokens and contacts are never logged.
"""

import hashlib
import hmac
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import ClientToken, ClientVerification
from appointments.domain.clients import ClientContact
from appointments.errors import CommittedRejection
from appointments.ports.email import EmailPort
from appointments.ports.messaging import DeliveryError, MessagingPort
from appointments.ports.random import RandomSource
from appointments.services import clients

CODE_TTL = timedelta(minutes=10)
TOKEN_TTL = timedelta(minutes=60)
MAX_ATTEMPTS = 5
TOKEN_PREFIX = "ctk_"  # noqa: S105 - a public prefix, not a secret
TOKEN_SECRET_LENGTH = 43  # base62, ~256 bits

CodeChannel = Literal["sms", "whatsapp", "email"]
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Delivery:
    channel: CodeChannel
    to: str
    code: str


@dataclass(frozen=True)
class CodeRequested:
    id: uuid.UUID
    expires_at: datetime
    delivery: Delivery | None  # None: no such client, nothing to send


@dataclass(frozen=True)
class ClientTokenIssued:
    client_token: str
    client_id: uuid.UUID
    expires_at: datetime


def code_hash(verification_id: uuid.UUID, code: str) -> bytes:
    return hashlib.sha256(verification_id.bytes + code.encode()).digest()


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _random_uuid(random: RandomSource) -> uuid.UUID:
    return uuid.UUID(hex=random.choice("0123456789abcdef", 32), version=4)


async def request_code(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    channel: CodeChannel,
    contact: ClientContact,
    now: datetime,
    random: RandomSource,
) -> CodeRequested:
    verification_id = _random_uuid(random)
    expires_at = now + CODE_TTL
    client = await clients.find(conn, contact)
    if client is None:
        return CodeRequested(verification_id, expires_at, None)
    code = random.digits(6)
    await conn.execute(
        insert(ClientVerification).values(
            id=verification_id,
            company_id=company_id,
            client_id=client["id"],
            channel=channel,
            code_hash=code_hash(verification_id, code),
            expires_at=expires_at,
            created_at=now,
        )
    )
    to = contact.email if channel == "email" else contact.phone_e164
    if to is None:
        raise ValueError(f"channel {channel} needs its contact")  # the schema prevents this
    return CodeRequested(verification_id, expires_at, Delivery(channel, to, code))


async def deliver(delivery: Delivery, messaging: MessagingPort, email: EmailPort) -> None:
    """A failed send is logged without details; the caller's answer does not change."""
    minutes = str(int(CODE_TTL.total_seconds() // 60))
    text = f"Your verification code is {delivery.code}. It is valid for {minutes} minutes."
    try:
        if delivery.channel == "sms":
            await messaging.send_sms(delivery.to, text)
        elif delivery.channel == "whatsapp":
            variables = {"code": delivery.code, "minutes": minutes}
            await messaging.send_whatsapp(delivery.to, "verification_code", variables)
        else:
            await email.send(delivery.to, "Your verification code", text)
    except DeliveryError:
        log.warning("verification code delivery failed", extra={"channel": delivery.channel})


def _invalid() -> CommittedRejection:
    return CommittedRejection(422, "code_invalid", "the code is not valid")


async def check_code(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    verification_id: uuid.UUID,
    code: str,
    now: datetime,
    random: RandomSource,
) -> ClientTokenIssued:
    """Unknown, used or locked verifications and wrong codes are `code_invalid` (a wrong
    code counts an attempt); past expiry `code_expired`."""
    row = await _locked(conn, verification_id)
    if row is None or row["verified_at"] is not None or row["attempts"] >= MAX_ATTEMPTS:
        raise _invalid()
    if row["expires_at"] <= now:
        raise CommittedRejection(422, "code_expired", "the code has expired")
    if not hmac.compare_digest(row["code_hash"], code_hash(verification_id, code)):
        await conn.execute(
            update(ClientVerification)
            .where(ClientVerification.id == verification_id)
            .values(attempts=ClientVerification.attempts + 1)
        )
        raise _invalid()
    await conn.execute(
        update(ClientVerification)
        .where(ClientVerification.id == verification_id)
        .values(verified_at=now)
    )
    return await _issue_token(conn, company_id, row, now, random)


async def _locked(conn: AsyncConnection, verification_id: uuid.UUID) -> dict[str, Any] | None:
    query = (
        select(ClientVerification).where(ClientVerification.id == verification_id).with_for_update()
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def _issue_token(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    verification: dict[str, Any],
    now: datetime,
    random: RandomSource,
) -> ClientTokenIssued:
    token = TOKEN_PREFIX + random.token(TOKEN_SECRET_LENGTH)
    expires_at = now + TOKEN_TTL
    await conn.execute(
        insert(ClientToken).values(
            company_id=company_id,
            client_id=verification["client_id"],
            verification_id=verification["id"],
            token_hash=token_hash(token),
            expires_at=expires_at,
            created_at=now,
        )
    )
    return ClientTokenIssued(token, verification["client_id"], expires_at)


async def client_for_token(conn: AsyncConnection, token: str, now: datetime) -> uuid.UUID | None:
    """The client of an unexpired token of the current company (RLS), else None."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    client_id = await conn.scalar(
        select(ClientToken.client_id).where(
            ClientToken.token_hash == token_hash(token), ClientToken.expires_at > now
        )
    )
    return client_id
