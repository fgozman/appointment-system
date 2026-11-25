"""API key format (SPEC 10.4): prefix, key id, secret, CRC32 checksum; SHA-256 storage."""

import hashlib
import re

import pytest

from appointments.domain.api_keys import (
    generate_api_key,
    hash_api_key,
    hashes_match,
    parse_api_key,
)
from tests.fakes.random import FakeRandomSource

SECRET_KEY = re.compile(r"^apk_live_[0-9A-Za-z]{12}_[0-9A-Za-z]{36}$")
PUBLISHABLE_KEY = re.compile(r"^apk_pub_[0-9A-Za-z]{12}_[0-9A-Za-z]{36}$")


def test_T_P2_01_generated_keys_have_the_documented_format() -> None:
    random = FakeRandomSource(seed=1)
    secret = generate_api_key(random, "secret")
    publishable = generate_api_key(random, "publishable")
    assert SECRET_KEY.match(secret.key)
    assert PUBLISHABLE_KEY.match(publishable.key)
    assert secret.key_id == secret.key.split("_")[2]
    assert secret.key_hash == hashlib.sha256(secret.key.encode()).digest()


def test_T_P2_01_well_formed_key_parses_to_kind_and_key_id() -> None:
    generated = generate_api_key(FakeRandomSource(seed=2), "publishable")
    parsed = parse_api_key(generated.key)
    assert parsed is not None
    assert parsed.kind == "publishable"
    assert parsed.key_id == generated.key_id


def _flip_last(key: str) -> str:
    return key[:-1] + ("A" if key[-1] != "A" else "B")


@pytest.mark.parametrize(
    "mangle",
    [
        pytest.param(_flip_last, id="bad-checksum"),
        pytest.param(lambda k: k[:-1], id="too-short"),
        pytest.param(lambda k: k + "x", id="too-long"),
        pytest.param(lambda k: k + "\n", id="trailing-newline"),
        pytest.param(lambda k: k.replace("apk_live_", "apk_test_"), id="unknown-prefix"),
        pytest.param(lambda k: k.replace("_", "-"), id="wrong-separators"),
        pytest.param(lambda k: k[:20] + "!" + k[21:], id="non-base62"),
        pytest.param(lambda k: "apk_", id="prefix-only"),
        pytest.param(lambda k: "", id="empty"),
    ],
)
def test_T_P2_01_malformed_or_bad_checksum_keys_do_not_parse(mangle: object) -> None:
    key = generate_api_key(FakeRandomSource(seed=3), "secret").key
    assert callable(mangle)
    assert parse_api_key(mangle(key)) is None


def test_T_P2_01_secret_change_breaks_the_checksum() -> None:
    key = generate_api_key(FakeRandomSource(seed=4), "secret").key
    body, checksum = key[:-6], key[-6:]
    tampered = body[:-1] + ("a" if body[-1] != "a" else "b") + checksum
    assert parse_api_key(tampered) is None


def test_T_P2_01_hash_comparison_is_exact() -> None:
    key = generate_api_key(FakeRandomSource(seed=5), "secret").key
    assert hashes_match(hash_api_key(key), hashlib.sha256(key.encode()).digest())
    assert not hashes_match(hash_api_key(key), hash_api_key(key + "x"))
