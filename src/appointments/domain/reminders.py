"""Reminder timing (BR-09): one reminder per offset before the start; offsets already past at
booking are skipped; reminders in quiet hours (company wall time) move to the end of quiet
hours, or, when that is after the appointment start, to the start of those quiet hours.
A start of quiet hours already past is sent at once (the next worker run)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class QuietHours:
    start: time
    end: time
    tz: ZoneInfo


def _at(day: date, wall: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, wall, tzinfo=tz).astimezone(UTC)


def in_quiet_hours(moment: datetime, quiet: QuietHours) -> bool:
    """Quiet hours are `[start, end)` in wall time; equal bounds mean none."""
    wall = moment.astimezone(quiet.tz).time()
    if quiet.start == quiet.end:
        return False
    if quiet.start < quiet.end:
        return quiet.start <= wall < quiet.end
    return wall >= quiet.start or wall < quiet.end


def _quiet_period(moment: datetime, quiet: QuietHours) -> tuple[datetime, datetime]:
    """Start and end of the quiet period containing `moment`."""
    local = moment.astimezone(quiet.tz)
    day = local.date()
    if quiet.start < quiet.end or local.time() >= quiet.start:
        start_day = day
    else:
        start_day = day - timedelta(days=1)
    end_day = start_day if quiet.start < quiet.end else start_day + timedelta(days=1)
    return _at(start_day, quiet.start, quiet.tz), _at(end_day, quiet.end, quiet.tz)


def shift_out_of_quiet_hours(
    send_at: datetime, appointment_start: datetime, quiet: QuietHours
) -> datetime:
    if not in_quiet_hours(send_at, quiet):
        return send_at
    quiet_start, quiet_end = _quiet_period(send_at, quiet)
    return quiet_start if quiet_end > appointment_start else quiet_end


def reminder_schedule(
    appointment_start: datetime, now: datetime, offsets: Sequence[int], quiet: QuietHours
) -> list[tuple[int, datetime]]:
    """`(offset_minutes, send_at)` for every offset not already past, largest offset first."""
    schedule = []
    for offset in sorted(set(offsets), reverse=True):
        planned = appointment_start - timedelta(minutes=offset)
        if planned <= now:
            continue
        send_at = shift_out_of_quiet_hours(planned, appointment_start, quiet)
        schedule.append((offset, max(send_at, now)))
    return schedule


def after_quiet_hours(moment: datetime, quiet: QuietHours) -> datetime:
    """`moment`, or the end of the quiet hours it falls in (waitlist offers, T-P7-10)."""
    if not in_quiet_hours(moment, quiet):
        return moment
    return _quiet_period(moment, quiet)[1]
