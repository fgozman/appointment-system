"""Configurable policies (SPEC 7): value types and the jsonb policy documents."""

import re
import zoneinfo
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from appointments.domain.clients import EMAIL_PATTERN, is_valid_e164

INT32_MAX = 2_147_483_647
_LANGUAGE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

PositiveInt = Annotated[int, Field(ge=1, le=INT32_MAX)]
NonNegativeInt = Annotated[int, Field(ge=0, le=INT32_MAX)]
DeadlinePolicy = Literal["auto_cancel", "keep_unconfirmed"]
LocationMode = Literal["fixed", "per_schedule_block"]
NotificationChannel = Literal["whatsapp", "sms", "email"]


def _time_zone(value: str) -> str:
    try:
        zoneinfo.ZoneInfo(value)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        raise ValueError("unknown IANA time zone") from None
    return value


def _language(value: str) -> str:
    if not _LANGUAGE.match(value):
        raise ValueError("expected a language tag such as 'ro' or 'pt-BR'")
    return value


def _email(value: str) -> str:
    if not EMAIL_PATTERN.match(value):
        raise ValueError("malformed email address")
    return value


def _e164(value: str) -> str:
    if not is_valid_e164(value):
        raise ValueError("expected a valid E.164 phone number")
    return value


def unique[T](values: list[T]) -> list[T]:
    if len(set(values)) != len(values):
        raise ValueError("values must be unique")
    return values


TimeZone = Annotated[str, AfterValidator(_time_zone)]
Language = Annotated[str, AfterValidator(_language)]
Email = Annotated[str, Field(max_length=320), AfterValidator(_email)]
E164 = Annotated[str, AfterValidator(_e164)]
ReminderOffsets = Annotated[list[PositiveInt], Field(max_length=10), AfterValidator(unique)]
NotificationFallback = Annotated[
    list[NotificationChannel], Field(min_length=1), AfterValidator(unique)
]
Languages = Annotated[list[Language], AfterValidator(unique)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoShowAction(_Strict):
    count: PositiveInt
    action: Literal["warn", "limit_active", "block"]
    limit: PositiveInt | None = None

    @model_validator(mode="after")
    def _limit_only_for_limit_active(self) -> Self:
        if (self.action == "limit_active") != (self.limit is not None):
            raise ValueError("`limit` is required for limit_active and only allowed there")
        return self


class NoShowPolicy(_Strict):
    counts_late_cancellation: bool
    window_months: PositiveInt
    actions: list[NoShowAction]
    prepaid_exempt: bool
    restricted_client_instructions: str | None = Field(
        default=None,
        max_length=1000,
        description="Told to a blocked client at session start and booking (BR-15)",
    )


class WaitlistPolicy(_Strict):
    offer_mode: Literal["sequential", "batch", "broadcast"]
    batch_size: PositiveInt
    priority: Literal["longest_waiting", "most_recent"]
    offer_window_near_minutes: PositiveInt
    offer_window_far_minutes: PositiveInt
    near_threshold_hours: PositiveInt
    max_offers_per_entry_per_day: PositiveInt
    waitlist_first: bool


class RetentionPolicy(_Strict):
    messages_days: PositiveInt
    appointments_months: PositiveInt
    waitlist_days: PositiveInt
    notifications_days: PositiveInt
    audit_months: PositiveInt
    security_events_months: PositiveInt
    inactive_clients_months: PositiveInt


# --- Effective policy (SPEC 7: `service override ?? company default`) ----------------------

SERVICE_POLICY_FIELDS = (
    "hold_minutes",
    "min_lead_minutes",
    "max_horizon_days",
    "reminder_offsets_minutes",
    "confirmation_deadline_minutes",
    "deadline_policy",
    "cancellation_cutoff_minutes",
    "max_active_per_client_service",
    "no_show_policy",
    "waitlist_policy",
)


@dataclass(frozen=True)
class EffectivePolicy:
    hold_minutes: int
    min_lead_minutes: int
    max_horizon_days: int
    reminder_offsets_minutes: list[int]
    confirmation_deadline_minutes: int
    deadline_policy: str
    cancellation_cutoff_minutes: int
    max_active_per_client_service: int
    no_show_policy: dict[str, Any]
    waitlist_policy: dict[str, Any]


def effective_policy(company: Mapping[str, Any], service: Mapping[str, Any]) -> EffectivePolicy:
    """Only None means "not overridden": 0, false and [] are real overrides.
    Policy documents (no-show, waitlist) are overridden whole."""

    def pick(field: str) -> Any:
        override = service.get(field)
        return company[field] if override is None else override

    return EffectivePolicy(**{field: pick(field) for field in SERVICE_POLICY_FIELDS})
