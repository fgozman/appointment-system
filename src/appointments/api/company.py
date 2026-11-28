from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator
from pydantic.json_schema import SkipJsonSchema

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.schemas import WallTime
from appointments.domain.policies import (
    E164,
    DeadlinePolicy,
    Email,
    Language,
    Languages,
    LocationMode,
    NonNegativeInt,
    NoShowPolicy,
    NotificationFallback,
    PositiveInt,
    ReminderOffsets,
    RetentionPolicy,
    TimeZone,
    WaitlistPolicy,
)
from appointments.services import company_settings

router = APIRouter(prefix="/v1", tags=["admin"])

NULLABLE_SETTINGS = frozenset({"inbox_email", "staff_whatsapp_e164"})


class CompanySettings(BaseModel):
    id: UUID
    name: str
    slug: str
    status: Literal["active", "suspended"]
    time_zone: str
    default_language: str
    supported_languages: list[str]
    pivot_languages: list[str]
    hold_minutes: int
    min_lead_minutes: int
    max_horizon_days: int
    slots_shown: int
    reminder_offsets_minutes: list[int]
    quiet_hours_start: WallTime
    quiet_hours_end: WallTime
    confirmation_deadline_minutes: int
    deadline_policy: DeadlinePolicy
    cancellation_cutoff_minutes: int
    max_active_per_client_service: int
    max_waitlist_per_client: int
    notification_fallback: list[str]
    session_idle_minutes: int
    max_turns_per_session: int
    location_mode: LocationMode
    no_show_policy: NoShowPolicy
    waitlist_policy: WaitlistPolicy
    retention_policy: RetentionPolicy
    inbox_email: str | None
    staff_whatsapp_e164: str | None
    updated_at: datetime


class CompanySettingsPatch(BaseModel):
    """Settings and policy defaults. Fields left out stay unchanged; only `inbox_email` and
    `staff_whatsapp_e164` may be set to null. Policy documents (`no_show_policy`,
    `waitlist_policy`, `retention_policy`) are replaced whole. Name, slug and status belong
    to the platform API."""

    model_config = ConfigDict(extra="forbid")

    time_zone: TimeZone | SkipJsonSchema[None] = None
    default_language: Language | SkipJsonSchema[None] = None
    supported_languages: Languages | SkipJsonSchema[None] = None
    pivot_languages: Languages | SkipJsonSchema[None] = None
    hold_minutes: PositiveInt | SkipJsonSchema[None] = None
    min_lead_minutes: NonNegativeInt | SkipJsonSchema[None] = None
    max_horizon_days: PositiveInt | SkipJsonSchema[None] = None
    slots_shown: PositiveInt | SkipJsonSchema[None] = None
    reminder_offsets_minutes: ReminderOffsets | SkipJsonSchema[None] = None
    quiet_hours_start: WallTime | SkipJsonSchema[None] = None
    quiet_hours_end: WallTime | SkipJsonSchema[None] = None
    confirmation_deadline_minutes: NonNegativeInt | SkipJsonSchema[None] = None
    deadline_policy: DeadlinePolicy | SkipJsonSchema[None] = None
    cancellation_cutoff_minutes: NonNegativeInt | SkipJsonSchema[None] = None
    max_active_per_client_service: PositiveInt | SkipJsonSchema[None] = None
    max_waitlist_per_client: NonNegativeInt | SkipJsonSchema[None] = None
    notification_fallback: NotificationFallback | SkipJsonSchema[None] = None
    session_idle_minutes: PositiveInt | SkipJsonSchema[None] = None
    max_turns_per_session: PositiveInt | SkipJsonSchema[None] = None
    location_mode: LocationMode | SkipJsonSchema[None] = None
    no_show_policy: NoShowPolicy | SkipJsonSchema[None] = None
    waitlist_policy: WaitlistPolicy | SkipJsonSchema[None] = None
    retention_policy: RetentionPolicy | SkipJsonSchema[None] = None
    inbox_email: Email | None = None
    staff_whatsapp_e164: E164 | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _null_only_where_nullable(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None and info.field_name not in NULLABLE_SETTINGS:
            raise ValueError("may be left out but not set to null")
        return value


@router.get("/company", response_model=CompanySettings)
async def get_company(ctx: Annotated[TenantContext, Depends(tenant("admin"))]) -> Any:
    """The company's settings and policy defaults (SPEC 7)."""
    async with ctx.transaction() as conn:
        return await company_settings.get_settings(conn)


@router.patch("/company", response_model=CompanySettings)
async def patch_company(
    patch: CompanySettingsPatch, ctx: Annotated[TenantContext, Depends(tenant("admin"))]
) -> Any:
    """Change settings and policy defaults; 422 `invalid_request` on invalid values."""
    async with ctx.transaction() as conn:
        return await company_settings.update_settings(conn, _changes(patch), ctx.clock.now())


def _changes(patch: CompanySettingsPatch) -> dict[str, Any]:
    changes = patch.model_dump(exclude_unset=True)
    for name in ("no_show_policy", "waitlist_policy", "retention_policy"):
        if name in changes:  # stored without null keys, like the migration defaults
            changes[name] = getattr(patch, name).model_dump(exclude_none=True)
    return changes
