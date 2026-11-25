"""Encryption at rest for webhook signing secrets (SPEC 13): AES-256-GCM.

Ciphertext layout: 12-byte random nonce followed by the GCM output (ciphertext + tag).
"""

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12


class SecretBox:
    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("the encryption key must be 32 bytes")
        self._aead = AESGCM(key)

    @classmethod
    def from_base64(cls, value: str) -> "SecretBox":
        try:
            key = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("the encryption key must be 32 bytes, base64-encoded") from None
        if len(key) != 32:
            raise ValueError("the encryption key must be 32 bytes, base64-encoded")
        return cls(key)

    def encrypt(self, plaintext: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext.encode(), None)

    def decrypt(self, sealed: bytes) -> str:
        try:
            plain = self._aead.decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], None)
        except InvalidTag:
            raise ValueError("cannot decrypt: wrong key or tampered ciphertext") from None
        return plain.decode()
