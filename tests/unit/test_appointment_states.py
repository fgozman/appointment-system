"""T-P4-19: the appointment state machine of SPEC 5.2."""

import pytest

from appointments.domain.appointment_states import (
    FINAL,
    InvalidTransitionError,
    transition,
)

ALLOWED = [
    ("held", "booked"),
    ("held", "expired"),
    ("booked", "confirmed"),
    ("booked", "cancelled"),
    ("confirmed", "cancelled"),
    ("booked", "completed"),
    ("confirmed", "completed"),
    ("booked", "no_show"),
    ("confirmed", "no_show"),
]
STATUSES = ["held", "booked", "confirmed", "cancelled", "expired", "completed", "no_show"]
FORBIDDEN = [(a, b) for a in STATUSES for b in STATUSES if (a, b) not in ALLOWED]


@pytest.mark.parametrize(("current", "target"), ALLOWED)
def test_T_P4_19_every_allowed_transition_succeeds(current: str, target: str) -> None:
    assert transition(current, target) == target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("held", "confirmed"),
        ("held", "cancelled"),
        ("booked", "held"),
        ("confirmed", "booked"),
        ("cancelled", "booked"),
        ("expired", "held"),
        ("completed", "no_show"),
        ("no_show", "completed"),
        ("booked", "booked"),
    ],
)
def test_T_P4_19_forbidden_samples_raise_invalid_transition(current: str, target: str) -> None:
    with pytest.raises(InvalidTransitionError) as raised:
        transition(current, target)
    assert (raised.value.current, raised.value.target) == (current, target)


@pytest.mark.parametrize(("current", "target"), FORBIDDEN)
def test_T_P4_19_every_other_pair_is_forbidden(current: str, target: str) -> None:
    with pytest.raises(InvalidTransitionError):
        transition(current, target)


@pytest.mark.parametrize("final", sorted(FINAL))
def test_T_P4_19_final_states_have_no_way_out(final: str) -> None:
    assert final in {"expired", "cancelled", "completed", "no_show"}
    for target in STATUSES:
        with pytest.raises(InvalidTransitionError):
            transition(final, target)
