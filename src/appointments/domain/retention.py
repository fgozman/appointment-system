"""Retention cutoffs (SPEC 14): data older than its cutoff is deleted or anonymised. Day
periods count real time back from now; month periods are calendar months back at the same
company wall time (as the no-show window, BR-15)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from appointments.domain.no_shows import add_months

RUN_AT = time(3, 0)  # the nightly run starts at 03:00 company time
DEFAULT_POLICY = {
    "messages_days": 90,
    "appointments_months": 24,
    "waitlist_days": 30,
    "notifications_days": 90,
    "audit_months": 24,
    "security_events_months": 24,
    "inactive_clients_months": 24,
}


@dataclass(frozen=True)
class Cutoffs:
    transcripts: datetime  # sessions that ended before this lose their transcript
    appointments: datetime  # appointments that ended before this are anonymised
    waitlist: datetime  # entries whose range ended before this are deleted
    notifications: datetime
    audit: datetime
    security_events: datetime
    inactive_clients: datetime  # last activity before this, no active appointment


def cutoffs(policy: Mapping[str, Any], now: datetime, tz: ZoneInfo) -> Cutoffs:
    p = {**DEFAULT_POLICY, **policy}

    def days(key: str) -> datetime:
        return now - timedelta(days=int(p[key]))

    def months(key: str) -> datetime:
        return add_months(now, -int(p[key]), tz)

    return Cutoffs(
        transcripts=days("messages_days"),
        appointments=months("appointments_months"),
        waitlist=days("waitlist_days"),
        notifications=days("notifications_days"),
        audit=months("audit_months"),
        security_events=months("security_events_months"),
        inactive_clients=months("inactive_clients_months"),
    )


def platform_cutoff(now: datetime) -> datetime:
    """Security events without a company (platform, repeated failures): the default period,
    in UTC."""
    return add_months(now, -DEFAULT_POLICY["security_events_months"], ZoneInfo("UTC"))
