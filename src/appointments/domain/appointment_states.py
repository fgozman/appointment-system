"""Appointment state machine (SPEC 5.2). Every status change goes through `transition`."""

from typing import Literal

Status = Literal["held", "booked", "confirmed", "cancelled", "expired", "completed", "no_show"]

TRANSITIONS: dict[str, frozenset[str]] = {
    "held": frozenset({"booked", "expired"}),
    "booked": frozenset({"confirmed", "cancelled", "completed", "no_show"}),
    "confirmed": frozenset({"cancelled", "completed", "no_show"}),
}
FINAL = frozenset({"expired", "cancelled", "completed", "no_show"})


class InvalidTransitionError(ValueError):
    def __init__(self, current: str, target: str) -> None:
        super().__init__(f"cannot change an appointment from {current} to {target}")
        self.current = current
        self.target = target


def transition(current: str, target: str) -> str:
    """Return `target` if 5.2 allows `current -> target`, else raise."""
    if target not in TRANSITIONS.get(current, frozenset()):
        raise InvalidTransitionError(current, target)
    return target
