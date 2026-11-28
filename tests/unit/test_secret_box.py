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


# --- R-07: rotating WEBHOOK_SECRET_ENCRYPTION_KEY without downtime (Phase 10) ----------

NEW_KEY = base64.b64encode(bytes(range(32, 64))).decode()


def test_P10_previous_key_still_decrypts_while_the_new_key_encrypts() -> None:
    old = SecretBox.from_base64(KEY)
    rotating = SecretBox.from_base64(NEW_KEY, previous=KEY)
    sealed_old = old.encrypt("whsec_old")
    assert rotating.decrypt(sealed_old) == "whsec_old"
    sealed_new = rotating.encrypt("whsec_new")
    assert SecretBox.from_base64(NEW_KEY).decrypt(sealed_new) == "whsec_new"
    with pytest.raises(ValueError, match="cannot decrypt"):
        old.decrypt(sealed_new)


def test_P10_needs_reencryption_tells_old_ciphertexts_apart() -> None:
    rotating = SecretBox.from_base64(NEW_KEY, previous=KEY)
    assert rotating.needs_reencryption(SecretBox.from_base64(KEY).encrypt("x"))
    assert not rotating.needs_reencryption(rotating.encrypt("x"))


def test_P10_invalid_previous_key_is_refused() -> None:
    with pytest.raises(ValueError, match="previous"):
        SecretBox.from_base64(NEW_KEY, previous="not-base64!")
