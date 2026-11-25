"""T-P2-14: webhook signing secrets are encrypted at rest (AES-256-GCM, SPEC 13)."""

import base64

import pytest

from appointments.crypto import SecretBox

KEY = base64.b64encode(bytes(range(32))).decode()


def test_T_P2_14_round_trip_and_ciphertext_hides_the_secret() -> None:
    box = SecretBox.from_base64(KEY)
    sealed = box.encrypt("whsec_abc123")
    assert b"whsec_abc123" not in sealed
    assert box.decrypt(sealed) == "whsec_abc123"
    assert box.encrypt("whsec_abc123") != sealed  # fresh nonce each time


def test_T_P2_14_tampering_or_wrong_key_is_detected() -> None:
    box = SecretBox.from_base64(KEY)
    sealed = bytearray(box.encrypt("secret"))
    sealed[-1] ^= 1
    with pytest.raises(ValueError, match="decrypt"):
        box.decrypt(bytes(sealed))
    other = SecretBox.from_base64(base64.b64encode(b"\x01" * 32).decode())
    with pytest.raises(ValueError, match="decrypt"):
        other.decrypt(box.encrypt("secret"))


@pytest.mark.parametrize("key", ["", "not base64!", base64.b64encode(b"short").decode()])
def test_T_P2_14_key_must_be_32_bytes_of_base64(key: str) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        SecretBox.from_base64(key)
