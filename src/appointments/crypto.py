"""Encryption at rest for webhook signing secrets (SPEC 13): AES-256-GCM.

Ciphertext layout: 12-byte random nonce followed by the GCM output (ciphertext + tag).
Key rotation (runbook R-07): the new key encrypts, previous keys only decrypt until
`appointments reencrypt-webhook-secrets` has moved every stored secret to the new key.
"""

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12


def _key(value: str, name: str) -> bytes:
    try:
        key = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(f"the {name} must be 32 bytes, base64-encoded") from None
    if len(key) != 32:
        raise ValueError(f"the {name} must be 32 bytes, base64-encoded")
    return key


class SecretBox:
    def __init__(self, key: bytes, previous: tuple[bytes, ...] = ()) -> None:
        if len(key) != 32 or any(len(k) != 32 for k in previous):
            raise ValueError("the encryption key must be 32 bytes")
        self._aead = AESGCM(key)
        self._previous = tuple(AESGCM(k) for k in previous)

    @classmethod
    def from_base64(cls, value: str, previous: str | None = None) -> "SecretBox":
        old = (_key(previous, "previous encryption key"),) if previous else ()
        return cls(_key(value, "encryption key"), old)

    def encrypt(self, plaintext: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext.encode(), None)

    def decrypt(self, sealed: bytes) -> str:
        for aead in (self._aead, *self._previous):
            try:
                return aead.decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], None).decode()
            except InvalidTag:
                continue
        raise ValueError("cannot decrypt: wrong key or tampered ciphertext")

    def needs_reencryption(self, sealed: bytes) -> bool:
        """True when only a previous key opens `sealed` (ValueError when no key does)."""
        try:
            self._aead.decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], None)
        except InvalidTag:
            self.decrypt(sealed)
            return True
        return False
