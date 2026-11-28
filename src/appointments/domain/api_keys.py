"""API key format (SPEC 10.4).

`apk_live_<key_id>_<secret><checksum>` (secret keys) or `apk_pub_...` (publishable keys):
`key_id` 12 base62 characters, `secret` 30 base62 characters (about 178 bits) and
`checksum` 6 base62 characters of CRC32 over everything before it, so malformed keys are
rejected before any database lookup. Only the SHA-256 of the full key is stored.
"""

import hashlib
import hmac
import re
import zlib
from dataclasses import dataclass
from typing import Literal

from appointments.ports.random import RandomSource

ApiKeyKind = Literal["secret", "publishable"]

API_KEY_PREFIX = "apk_"
KEY_ID_LENGTH = 12
SECRET_LENGTH = 30
CHECKSUM_LENGTH = 6
BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

_PREFIX_BY_KIND: dict[ApiKeyKind, str] = {"secret": "apk_live_", "publishable": "apk_pub_"}  # nosec B105 - prefixes
_KIND_BY_TAG: dict[str, ApiKeyKind] = {"live": "secret", "pub": "publishable"}
_FORMAT = re.compile(
    rf"apk_(?P<tag>live|pub)_(?P<key_id>[0-9A-Za-z]{{{KEY_ID_LENGTH}}})_"
    rf"[0-9A-Za-z]{{{SECRET_LENGTH}}}(?P<checksum>[0-9A-Za-z]{{{CHECKSUM_LENGTH}}})"
)


@dataclass(frozen=True)
class GeneratedApiKey:
    key: str  # shown once, never stored
    key_id: str
    key_hash: bytes


@dataclass(frozen=True)
class ParsedApiKey:
    kind: ApiKeyKind
    key_id: str


def _checksum(body: str) -> str:
    value = zlib.crc32(body.encode("ascii"))
    chars = []
    for _ in range(CHECKSUM_LENGTH):
        value, index = divmod(value, len(BASE62))
        chars.append(BASE62[index])
    return "".join(reversed(chars))


def hash_api_key(key: str) -> bytes:
    return hashlib.sha256(key.encode("utf-8")).digest()


def hashes_match(stored: bytes, presented: bytes) -> bool:
    return hmac.compare_digest(stored, presented)


def generate_api_key(source: RandomSource, kind: ApiKeyKind) -> GeneratedApiKey:
    key_id = source.choice(BASE62, KEY_ID_LENGTH)
    body = f"{_PREFIX_BY_KIND[kind]}{key_id}_{source.choice(BASE62, SECRET_LENGTH)}"
    key = body + _checksum(body)
    return GeneratedApiKey(key=key, key_id=key_id, key_hash=hash_api_key(key))


def parse_api_key(credential: str) -> ParsedApiKey | None:
    """Kind and key id of a well-formed key with a valid checksum, else None."""
    match = _FORMAT.fullmatch(credential)
    if match is None or _checksum(credential[:-CHECKSUM_LENGTH]) != match["checksum"]:
        return None
    return ParsedApiKey(kind=_KIND_BY_TAG[match["tag"]], key_id=match["key_id"])
