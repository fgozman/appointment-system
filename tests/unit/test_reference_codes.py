import re

from appointments.adapters.system_random import SystemRandomSource
from appointments.domain.reference_codes import (
    REFERENCE_CODE_ALPHABET,
    REFERENCE_CODE_PATTERN,
    generate_reference_code,
)
from tests.fakes.random import FakeRandomSource

SPEC_PATTERN = re.compile(r"^APT-[2-9A-HJ-NP-Z]{6}$")


def test_T_P1_12_alphabet_is_the_spec_alphabet() -> None:
    assert REFERENCE_CODE_ALPHABET == "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    assert not set("01IO") & set(REFERENCE_CODE_ALPHABET)
    assert REFERENCE_CODE_PATTERN.pattern == SPEC_PATTERN.pattern


def test_T_P1_12_codes_match_pattern() -> None:
    rnd = FakeRandomSource(seed=3)
    codes = [generate_reference_code(rnd) for _ in range(500)]
    assert all(SPEC_PATTERN.match(code) for code in codes)
    assert len(set(codes)) > 490
    assert SPEC_PATTERN.match(generate_reference_code(SystemRandomSource()))


def test_T_P1_12_codes_are_deterministic_with_seeded_random() -> None:
    a, b = FakeRandomSource(seed=9), FakeRandomSource(seed=9)
    assert [generate_reference_code(a) for _ in range(3)] == [
        generate_reference_code(b) for _ in range(3)
    ]


def test_random_source_choice_draws_from_alphabet() -> None:
    for rnd in (FakeRandomSource(seed=1), SystemRandomSource()):
        drawn = rnd.choice("AB", 40)
        assert len(drawn) == 40
        assert set(drawn) <= {"A", "B"}
