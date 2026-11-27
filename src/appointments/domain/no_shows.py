"""No-show evaluation (BR-15, SPEC 7 no-show policy), pure.

A client's standing is computed from their marked appointments at `now`, never stored, so a
restriction lifts by itself when marks leave the rolling window. A mark counts while `now`
is before the same company wall time `window_months` calendar months after its start.
"""

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from appointments.domain.booking import Restriction

LATE_CANCEL_REASONS = frozenset({"client_request", "staff_request"})
RESTRICTING = frozenset({"limit_active", "block"})


@dataclass(frozen=True)
class Mark:
    """A `no_show` or `cancelled` appointment of the client."""

    start: datetime
    status: Literal["no_show", "cancelled"]
    prepaid: bool = False  # payment_status paid or partly_paid
    excused: bool = False  # staff reclassified the no-show
    cancel_reason: str | None = None
    cancelled_at: datetime | None = None
    cutoff_minutes: int = 0  # effective cancellation_cutoff_minutes of its service
    marked_at: datetime | None = None  # outcome_marked_at or cancelled_at; else the start

    @property
    def recorded_at(self) -> datetime:
        return self.marked_at or self.start


@dataclass(frozen=True)
class Standing:
    count: int
    action: Literal["warn", "limit_active", "block"] | None
    limit: int | None
    until: datetime | None  # when the count drops below the action's threshold
    instructions: str | None


def add_months(moment: datetime, months: int, tz: ZoneInfo) -> datetime:
    """The same wall time in `tz`, `months` calendar months later (day clamped)."""
    local = moment.astimezone(tz)
    year, month = divmod(local.month - 1 + months, 12)
    year, month = local.year + year, month + 1
    day = min(local.day, calendar.monthrange(year, month)[1])
    return local.replace(year=year, month=month, day=day)


def _is_counted_kind(mark: Mark, policy: Mapping[str, Any]) -> bool:
    if mark.status == "no_show":
        return not mark.excused and not (policy["prepaid_exempt"] and mark.prepaid)
    if not policy["counts_late_cancellation"] or mark.cancel_reason not in LATE_CANCEL_REASONS:
        return False
    deadline = mark.start - timedelta(minutes=mark.cutoff_minutes)
    return mark.cancelled_at is not None and mark.cancelled_at > deadline


def standing(
    marks: Sequence[Mark],
    policy: Mapping[str, Any],
    now: datetime,
    tz: ZoneInfo,
    cleared_at: datetime | None = None,
) -> Standing:
    window = policy["window_months"]
    drops = sorted(
        drop
        for mark in marks
        if _is_counted_kind(mark, policy)
        and (cleared_at is None or mark.recorded_at > cleared_at)
        and (drop := add_months(mark.start, window, tz)) > now
    )
    count = len(drops)
    reached = [a for a in policy["actions"] if a["count"] <= count]
    instructions = policy.get("restricted_client_instructions")
    if not reached:
        return Standing(count, None, None, None, instructions)
    action = max(reached, key=lambda a: a["count"])
    until = drops[count - action["count"]]
    return Standing(count, action["action"], action.get("limit"), until, instructions)


def restriction(found: Standing) -> Restriction | None:
    """What booking enforces: `warn` restricts nothing."""
    if found.action not in RESTRICTING:
        return None
    return Restriction(found.action, found.limit)
