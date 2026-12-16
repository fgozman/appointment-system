"""Twilio request validation and callback parsing (SPEC 10.2 Inbound)."""

import base64
import hashlib
import hmac
from collections.abc import Mapping

from appointments.domain.clients import is_valid_e164


def signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    """Base64 HMAC-SHA1 over the full URL followed by every parameter, sorted by name."""
    payload = url + "".join(name + params[name] for name in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def is_valid(auth_token: str, url: str, params: Mapping[str, str], header: str | None) -> bool:
    if not auth_token or not header:
        return False
    # bytes: compare_digest refuses non-ASCII str (headers decode as latin-1)
    return hmac.compare_digest(signature(auth_token, url, params).encode(), header.encode())


def sender(from_field: str) -> tuple[str, str] | None:
    """`whatsapp:+40…` → (`whatsapp`, phone); `+40…` → (`sms`, phone); else None."""
    channel, _, phone = from_field.rpartition(":")
    channel = channel or "sms"
    if channel not in ("whatsapp", "sms") or not is_valid_e164(phone):
        return None
    return channel, phone
