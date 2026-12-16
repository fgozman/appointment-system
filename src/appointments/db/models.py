"""SQLAlchemy 2 models of SPEC section 11.

The Alembic migrations are the source of truth for the schema (constraints, triggers,
RLS); these models mirror tables, columns, keys and indexes, and a test keeps them in sync.
"""

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    CITEXT,
    DATERANGE,
    ENUM,
    INET,
    INT4RANGE,
    JSONB,
    TIMESTAMP,
    TSTZRANGE,
    Range,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _enum(name: str, *values: str) -> ENUM:
    return ENUM(*values, name=name, create_type=False)


CompanyStatus = _enum("company_status", "active", "suspended")
CompanyUserStatus = _enum("company_user_status", "invited", "active", "disabled")
SecurityActorType = _enum(
    "security_actor_type", "platform_admin", "company_user", "api_key", "system"
)
SecurityOutcome = _enum("security_outcome", "success", "failure")
ApiKeyKind = _enum("api_key_kind", "secret", "publishable")
WebhookDeliveryStatus = _enum("webhook_delivery_status", "pending", "delivered", "retrying", "dead")
ModelProvider = _enum(
    "model_provider", "anthropic", "bedrock", "vertex", "openai_compatible", "ollama"
)
SlotType = _enum("slot_type", "interval", "night_range")
FeeKind = _enum("fee_kind", "price", "deposit", "no_show_fee")
ResourceKind = _enum("resource_kind", "person", "asset")
ScheduleExceptionKind = _enum("schedule_exception_kind", "closed", "extra_open")
Channel = _enum("channel", "whatsapp", "sms", "email", "chat", "api")
LocationMode = _enum("location_mode", "fixed", "per_schedule_block")
DeadlinePolicy = _enum("deadline_policy", "auto_cancel", "keep_unconfirmed")
AppointmentStatus = _enum(
    "appointment_status",
    "held",
    "booked",
    "confirmed",
    "expired",
    "cancelled",
    "completed",
    "no_show",
)
HoldPurpose = _enum("hold_purpose", "client", "waitlist_offer")
CancelReason = _enum(
    "cancel_reason", "client_request", "staff_request", "auto_deadline", "rescheduled"
)
PaymentStatus = _enum("payment_status", "unpaid", "partly_paid", "paid", "refunded")
EventActorType = _enum("event_actor_type", "client", "company_user", "api_key", "system")
StaffActorType = _enum("staff_actor_type", "company_user", "api_key")
ReminderStatus = _enum("reminder_status", "pending", "sent", "skipped", "cancelled", "failed")
WaitlistEntryStatus = _enum(
    "waitlist_entry_status", "waiting", "offered", "fulfilled", "withdrawn", "expired"
)
WaitlistOfferStatus = _enum(
    "waitlist_offer_status", "open", "accepted", "declined", "expired", "taken"
)
SessionStatus = _enum("session_status", "open", "closed", "handed_off", "expired")
MessageRole = _enum("message_role", "client", "assistant", "staff", "system")
NotificationStatus = _enum(
    "notification_status", "queued", "sent", "delivered", "failed", "skipped"
)
InboxItemKind = _enum(
    "inbox_item_kind", "handoff", "unconfirmed", "unclear_reply", "past_cutoff", "not_understood"
)
InboxItemStatus = _enum("inbox_item_status", "open", "closed")

TZ = TIMESTAMP(timezone=True)
NOW = text("now()")
Money = Numeric(12, 2)


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: TZ,
        str: Text,
        int: Integer,
        bool: Boolean,
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
        time: Time,
        Decimal: Money,
        bytes: LargeBinary,
    }


def tenant_ref(column: str, table: str, ondelete: str | None = None) -> ForeignKeyConstraint:
    """Composite foreign key that keeps references inside one company."""
    return ForeignKeyConstraint(
        ["company_id", column], [f"{table}.company_id", f"{table}.id"], ondelete=ondelete
    )


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))


def _company() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("companies.id"))


def _created() -> Mapped[datetime]:
    return mapped_column(server_default=NOW)


def _updated() -> Mapped[datetime]:
    return mapped_column(server_default=NOW, onupdate=func.now())


def _flag(default: bool) -> Mapped[bool]:
    return mapped_column(server_default=text("true" if default else "false"))


def _enum_col(enum: ENUM, default: str | None = None) -> Any:
    if default is None:
        return mapped_column(enum)
    return mapped_column(enum, server_default=text(f"'{default}'"))


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str]
    slug: Mapped[str] = mapped_column(CITEXT, unique=True)
    time_zone: Mapped[str] = mapped_column(server_default=text("'Europe/Bucharest'"))
    default_language: Mapped[str]
    supported_languages: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    pivot_languages: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    hold_minutes: Mapped[int] = mapped_column(server_default=text("5"))
    min_lead_minutes: Mapped[int] = mapped_column(server_default=text("120"))
    max_horizon_days: Mapped[int] = mapped_column(server_default=text("60"))
    slots_shown: Mapped[int] = mapped_column(server_default=text("6"))
    reminder_offsets_minutes: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), server_default=text("'{1440,120}'")
    )
    quiet_hours_start: Mapped[time] = mapped_column(server_default=text("'21:00'"))
    quiet_hours_end: Mapped[time] = mapped_column(server_default=text("'08:00'"))
    confirmation_deadline_minutes: Mapped[int] = mapped_column(server_default=text("120"))
    deadline_policy: Mapped[str] = _enum_col(DeadlinePolicy, "keep_unconfirmed")
    cancellation_cutoff_minutes: Mapped[int] = mapped_column(server_default=text("120"))
    max_active_per_client_service: Mapped[int] = mapped_column(server_default=text("2"))
    max_waitlist_per_client: Mapped[int] = mapped_column(server_default=text("3"))
    notification_fallback: Mapped[list[str]] = mapped_column(
        ARRAY(Channel), server_default=text("'{whatsapp,sms,email}'")
    )
    session_idle_minutes: Mapped[int] = mapped_column(server_default=text("15"))
    max_turns_per_session: Mapped[int] = mapped_column(server_default=text("30"))
    location_mode: Mapped[str] = _enum_col(LocationMode, "fixed")
    no_show_policy: Mapped[dict[str, Any]] = mapped_column(server_default=FetchedValue())
    waitlist_policy: Mapped[dict[str, Any]] = mapped_column(server_default=FetchedValue())
    retention_policy: Mapped[dict[str, Any]] = mapped_column(server_default=FetchedValue())
    inbox_email: Mapped[str | None] = mapped_column(CITEXT)
    staff_whatsapp_e164: Mapped[str | None]
    status: Mapped[str] = _enum_col(CompanyStatus, "active")
    suspended_at: Mapped[datetime | None]
    suspended_reason: Mapped[str | None]
    idp_organization_id: Mapped[str | None] = mapped_column(unique=True)
    retention_run_on: Mapped[date | None]  # company-local day of the last retention run (0015)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class CompanyUser(Base):
    __tablename__ = "company_users"
    __table_args__ = (UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "email"))

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    idp_subject: Mapped[str | None] = mapped_column(unique=True)
    email: Mapped[str] = mapped_column(CITEXT)
    display_name: Mapped[str | None]
    roles: Mapped[list[str]] = mapped_column(ARRAY(Text))
    status: Mapped[str] = _enum_col(CompanyUserStatus, "invited")
    invited_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class SecurityEvent(Base):
    __tablename__ = "security_events"
    __table_args__ = (Index("security_events_company", "company_id", "created_at"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("companies.id"))
    actor_type: Mapped[str] = _enum_col(SecurityActorType)
    actor_id: Mapped[str | None]
    event_type: Mapped[str]
    outcome: Mapped[str] = _enum_col(SecurityOutcome)
    source_ip: Mapped[str | None] = mapped_column(INET)
    detail: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    created_at: Mapped[datetime] = _created()


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        tenant_ref("created_by", "company_users"),
        tenant_ref("rotated_from_id", "api_keys"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    name: Mapped[str]
    kind: Mapped[str] = _enum_col(ApiKeyKind)
    key_id: Mapped[str] = mapped_column(unique=True)
    key_hash: Mapped[bytes] = mapped_column(unique=True)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    allowed_origins: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID]
    rotated_from_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = _created()


class IdempotencyKey(Base):
    """Stored response of a creating POST (SPEC 10.1 idempotency)."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("company_id", "key"),
        Index("idempotency_keys_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    key: Mapped[uuid.UUID]
    method: Mapped[str]
    path: Mapped[str]
    request_hash: Mapped[bytes]
    response_status: Mapped[int]
    response_body: Mapped[dict[str, Any]]
    created_at: Mapped[datetime]


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"
    __table_args__ = (UniqueConstraint("company_id", "id"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    url: Mapped[str]
    secret_ciphertext: Mapped[bytes]
    event_types: Mapped[list[str]] = mapped_column(ARRAY(Text))
    active: Mapped[bool] = _flag(True)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        tenant_ref("endpoint_id", "webhook_endpoints"),
        UniqueConstraint("endpoint_id", "event_id"),
        Index(
            "webhook_deliveries_due",
            "next_attempt_at",
            postgresql_where=text(
                "status = ANY (ARRAY['pending'::webhook_delivery_status, "
                "'retrying'::webhook_delivery_status])"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    endpoint_id: Mapped[uuid.UUID]
    event_id: Mapped[uuid.UUID]
    event_type: Mapped[str]
    payload: Mapped[dict[str, Any]]
    status: Mapped[str] = _enum_col(WebhookDeliveryStatus, "pending")
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime | None]
    last_error: Mapped[str | None]
    delivered_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ModelAssignment(Base):
    """A `model_registry` row: global (company_id NULL) or a company override."""

    __tablename__ = "model_registry"
    __table_args__ = (UniqueConstraint("company_id", "node", postgresql_nulls_not_distinct=True),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("companies.id"))
    node: Mapped[str]
    provider: Mapped[str] = _enum_col(ModelProvider)
    model: Mapped[str]
    base_url: Mapped[str | None]
    temperature: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))
    max_tokens: Mapped[int | None]
    timeout_ms: Mapped[int | None]
    fallback_model: Mapped[str | None]
    escalation_model: Mapped[str | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ServiceCategory(Base):
    __tablename__ = "service_categories"
    __table_args__ = (UniqueConstraint("company_id", "id"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    name: Mapped[str]
    sort_order: Mapped[int] = mapped_column(server_default=text("0"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        tenant_ref("category_id", "service_categories"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    category_id: Mapped[uuid.UUID | None]
    name: Mapped[str]
    slot_type: Mapped[str] = _enum_col(SlotType)
    duration_minutes: Mapped[int | None]
    buffer_minutes: Mapped[int] = mapped_column(server_default=text("0"))
    check_in_time: Mapped[time | None]
    check_out_time: Mapped[time | None]
    fee_amount: Mapped[Decimal | None]
    fee_currency: Mapped[str | None] = mapped_column(CHAR(3))
    fee_kind: Mapped[str | None] = _enum_col(FeeKind)
    required_fields: Mapped[list[Any]] = mapped_column(server_default=text("'[]'"))
    sensitive: Mapped[bool] = _flag(False)
    active: Mapped[bool] = _flag(True)
    # Policy overrides (SPEC 7, fields marked "(service)"); NULL = company default.
    hold_minutes: Mapped[int | None]
    min_lead_minutes: Mapped[int | None]
    max_horizon_days: Mapped[int | None]
    reminder_offsets_minutes: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    confirmation_deadline_minutes: Mapped[int | None]
    deadline_policy: Mapped[str | None] = _enum_col(DeadlinePolicy)
    cancellation_cutoff_minutes: Mapped[int | None]
    max_active_per_client_service: Mapped[int | None]
    no_show_policy: Mapped[dict[str, Any] | None]
    waitlist_policy: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Location(Base):
    __tablename__ = "locations"
    __table_args__ = (UniqueConstraint("company_id", "id"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    name: Mapped[str]
    address: Mapped[str | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        tenant_ref("default_location_id", "locations"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    kind: Mapped[str] = _enum_col(ResourceKind)
    name: Mapped[str]
    capacity: Mapped[int] = mapped_column(server_default=text("1"))
    seats: Mapped[int | None]
    room_type: Mapped[str | None]
    default_location_id: Mapped[uuid.UUID | None]
    active: Mapped[bool] = _flag(True)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ServiceResource(Base):
    __tablename__ = "service_resources"
    __table_args__ = (
        PrimaryKeyConstraint("service_id", "resource_id"),
        tenant_ref("service_id", "services", ondelete="CASCADE"),
        tenant_ref("resource_id", "resources", ondelete="CASCADE"),
    )

    company_id: Mapped[uuid.UUID] = _company()
    service_id: Mapped[uuid.UUID]
    resource_id: Mapped[uuid.UUID]


class ScheduleBlock(Base):
    __tablename__ = "schedule_blocks"
    __table_args__ = (
        tenant_ref("resource_id", "resources", ondelete="CASCADE"),
        tenant_ref("location_id", "locations"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    resource_id: Mapped[uuid.UUID]
    weekday: Mapped[int] = mapped_column(SmallInteger)
    minutes: Mapped[Range[int]] = mapped_column(INT4RANGE)
    valid: Mapped[Range[date]] = mapped_column(DATERANGE)
    location_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = _created()


class ScheduleException(Base):
    __tablename__ = "schedule_exceptions"
    __table_args__ = (tenant_ref("resource_id", "resources", ondelete="CASCADE"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    resource_id: Mapped[uuid.UUID | None]
    kind: Mapped[str] = _enum_col(ScheduleExceptionKind)
    period: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    reason: Mapped[str | None]
    created_at: Mapped[datetime] = _created()


class StayRule(Base):
    __tablename__ = "stay_rules"

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    room_type: Mapped[str]
    dates: Mapped[Range[date]] = mapped_column(DATERANGE)
    min_nights: Mapped[int | None]
    max_nights: Mapped[int | None]
    closed_to_arrival: Mapped[bool] = _flag(False)
    closed_to_departure: Mapped[bool] = _flag(False)
    min_advance_days: Mapped[int | None]
    max_advance_days: Mapped[int | None]
    created_at: Mapped[datetime] = _created()


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "phone_e164"),
        UniqueConstraint("company_id", "email"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    phone_e164: Mapped[str | None]
    email: Mapped[str | None] = mapped_column(CITEXT)
    name: Mapped[str | None]
    language: Mapped[str | None]
    preferred_channel: Mapped[str | None] = _enum_col(Channel)
    restriction: Mapped[dict[str, Any] | None]
    restricted_until: Mapped[datetime | None]
    last_activity_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ClientConsent(Base):
    __tablename__ = "client_consents"
    __table_args__ = (
        tenant_ref("client_id", "clients", ondelete="CASCADE"),
        Index("client_consents_client", "client_id", "channel", "recorded_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID]
    channel: Mapped[str] = _enum_col(Channel)
    granted: Mapped[bool]
    source: Mapped[str]
    recorded_at: Mapped[datetime]


class ClientVerification(Base):
    __tablename__ = "client_verifications"
    __table_args__ = (tenant_ref("client_id", "clients", ondelete="CASCADE"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID]
    channel: Mapped[str] = _enum_col(Channel)
    code_hash: Mapped[bytes]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    expires_at: Mapped[datetime]
    verified_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class ClientToken(Base):
    __tablename__ = "client_tokens"
    __table_args__ = (
        tenant_ref("client_id", "clients", ondelete="CASCADE"),
        Index("client_tokens_expiry", "expires_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID]
    verification_id: Mapped[uuid.UUID | None]
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = _created()


class ClientErasure(Base):
    """An erased client (SPEC 14); a repeated erasure answers `result` again (0015)."""

    __tablename__ = "client_erasures"
    __table_args__ = (UniqueConstraint("company_id", "client_id"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID]
    erased_at: Mapped[datetime]
    actor_type: Mapped[str]
    actor_id: Mapped[str | None]
    result: Mapped[dict[str, Any]]


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (UniqueConstraint("company_id", "id"), tenant_ref("client_id", "clients"))

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID | None]
    channel: Mapped[str] = _enum_col(Channel)
    language: Mapped[str | None]
    status: Mapped[str] = _enum_col(SessionStatus, "open")
    graph_thread_id: Mapped[str] = mapped_column(unique=True)
    turns: Mapped[int] = mapped_column(server_default=text("0"))
    started_at: Mapped[datetime] = mapped_column(server_default=NOW)
    last_activity_at: Mapped[datetime] = mapped_column(server_default=NOW)
    ended_at: Mapped[datetime | None]
    turn_started_at: Mapped[datetime | None]  # 0019: the turn in progress (SPEC 12.1)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        tenant_ref("session_id", "sessions", ondelete="CASCADE"),
        Index("messages_session", "session_id", "created_at", "seq"),  # 0012
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    session_id: Mapped[uuid.UUID]
    role: Mapped[str] = _enum_col(MessageRole)
    content: Mapped[str]
    external_id: Mapped[str | None]
    created_at: Mapped[datetime] = _created()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))  # write order, 0012


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "reference_code", name="appointments_reference_code_unique"),
        tenant_ref("client_id", "clients"),
        tenant_ref("service_id", "services"),
        tenant_ref("resource_id", "resources"),
        tenant_ref("rescheduled_from_id", "appointments"),
        tenant_ref("session_id", "sessions"),
        Index("appointments_resource_period", "resource_id", "period", postgresql_using="gist"),
        Index(
            "appointments_held_expiry",
            "hold_expires_at",
            postgresql_where=text("status = 'held'::appointment_status"),
        ),
        Index("appointments_client", "company_id", "client_id"),
        Index("appointments_start", "company_id", func.lower(text("period"))),  # 0010
        Index(
            "appointments_retention",
            "company_id",
            func.upper(text("period")),
            postgresql_where=text("anonymised_at IS NULL"),
        ),  # 0015
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    reference_code: Mapped[str]
    client_id: Mapped[uuid.UUID | None]
    service_id: Mapped[uuid.UUID]
    resource_id: Mapped[uuid.UUID]
    period: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    party_size: Mapped[int | None]
    status: Mapped[str] = _enum_col(AppointmentStatus)
    hold_purpose: Mapped[str | None] = _enum_col(HoldPurpose)
    hold_expires_at: Mapped[datetime | None]
    # Set by the capacity trigger from resources.capacity; never written by code.
    exclusive: Mapped[bool] = _flag(False)
    booking_data: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    fee_amount: Mapped[Decimal | None]
    fee_currency: Mapped[str | None] = mapped_column(CHAR(3))
    fee_kind: Mapped[str | None] = _enum_col(FeeKind)
    payment_status: Mapped[str] = _enum_col(PaymentStatus, "unpaid")
    paid_amount: Mapped[Decimal | None]
    paid_currency: Mapped[str | None] = mapped_column(CHAR(3))  # migration 0010
    payment_reference: Mapped[str | None]
    booked_at: Mapped[datetime | None]
    confirmed_at: Mapped[datetime | None]
    cancelled_at: Mapped[datetime | None]
    cancel_reason: Mapped[str | None] = _enum_col(CancelReason)
    outcome_marked_at: Mapped[datetime | None]
    outcome_marked_by_type: Mapped[str | None] = _enum_col(StaffActorType)
    outcome_marked_by_id: Mapped[str | None]
    outcome_excused_at: Mapped[datetime | None]  # a reclassified no-show (0010)
    rescheduled_from_id: Mapped[uuid.UUID | None]
    created_via: Mapped[str] = _enum_col(Channel)
    session_id: Mapped[uuid.UUID | None]
    version: Mapped[int] = mapped_column(server_default=text("1"))
    anonymised_at: Mapped[datetime | None]  # client link and booking data removed (0015)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class AppointmentEvent(Base):
    __tablename__ = "appointment_events"
    __table_args__ = (
        tenant_ref("appointment_id", "appointments", ondelete="CASCADE"),
        Index("appointment_events_appointment", "appointment_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    appointment_id: Mapped[uuid.UUID]
    from_status: Mapped[str | None] = _enum_col(AppointmentStatus)
    to_status: Mapped[str] = _enum_col(AppointmentStatus)
    actor_type: Mapped[str] = _enum_col(EventActorType)
    actor_id: Mapped[str | None]
    channel: Mapped[str | None] = _enum_col(Channel)
    detail: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    created_at: Mapped[datetime] = _created()


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        tenant_ref("appointment_id", "appointments", ondelete="CASCADE"),
        UniqueConstraint("appointment_id", "offset_minutes"),
        Index(
            "reminders_due", "send_at", postgresql_where=text("status = 'pending'::reminder_status")
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    appointment_id: Mapped[uuid.UUID]
    offset_minutes: Mapped[int]
    send_at: Mapped[datetime]
    status: Mapped[str] = _enum_col(ReminderStatus, "pending")
    sent_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class WaitlistEntry(Base):
    __tablename__ = "waitlist_entries"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        tenant_ref("client_id", "clients", ondelete="CASCADE"),
        tenant_ref("service_id", "services"),
        tenant_ref("resource_id", "resources"),
        tenant_ref("fulfilled_appointment_id", "appointments"),
        Index("waitlist_entries_service", "company_id", "service_id", "status"),
        Index(
            "waitlist_entries_active_expiry",
            "expires_at",
            postgresql_where=text("status IN ('waiting', 'offered')"),
        ),  # 0011
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID]
    service_id: Mapped[uuid.UUID]
    resource_id: Mapped[uuid.UUID | None]
    wanted: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    preferred_times: Mapped[list[Any]] = mapped_column(server_default=text("'[]'"))
    party_size: Mapped[int | None]
    booking_data: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    status: Mapped[str] = _enum_col(WaitlistEntryStatus, "waiting")
    joined_at: Mapped[datetime] = mapped_column(server_default=NOW)
    expires_at: Mapped[datetime]
    fulfilled_appointment_id: Mapped[uuid.UUID | None]


class WaitlistOffer(Base):
    __tablename__ = "waitlist_offers"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        tenant_ref("entry_id", "waitlist_entries", ondelete="CASCADE"),
        tenant_ref("hold_id", "appointments"),
        tenant_ref("resource_id", "resources"),
        Index(
            "waitlist_offers_open",
            "expires_at",
            postgresql_where=text("status = 'open'::waitlist_offer_status"),
        ),
        Index("waitlist_offers_entry", "entry_id"),
        Index("waitlist_offers_hold", "hold_id"),
        Index("waitlist_offers_slot", "resource_id", func.lower(text("period"))),  # 0011
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    entry_id: Mapped[uuid.UUID]
    hold_id: Mapped[uuid.UUID | None]  # None: `waitlist_first` off (migration 0011)
    resource_id: Mapped[uuid.UUID]
    period: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    status: Mapped[str] = _enum_col(WaitlistOfferStatus, "open")
    offered_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    responded_at: Mapped[datetime | None]


class FaqEntry(Base):
    __tablename__ = "faq_entries"

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    question: Mapped[str]
    answer: Mapped[str]
    language: Mapped[str]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class MessageTemplate(Base):
    __tablename__ = "message_templates"
    __table_args__ = (UniqueConstraint("company_id", "key", "channel", "language"),)

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    key: Mapped[str]
    channel: Mapped[str] = _enum_col(Channel)
    language: Mapped[str]
    subject: Mapped[str | None]
    body: Mapped[str]
    whatsapp_template_name: Mapped[str | None]
    approved: Mapped[bool] = _flag(False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        tenant_ref("client_id", "clients", ondelete="CASCADE"),
        tenant_ref("appointment_id", "appointments"),
        tenant_ref("waitlist_offer_id", "waitlist_offers"),
        Index(
            "notifications_due",
            "send_after",
            postgresql_where=text("status = 'queued'::notification_status"),
        ),
        Index(
            "notifications_reminder_recipient",
            "recipient",
            "created_at",
            postgresql_where=text("template_key = 'reminder'::text"),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    client_id: Mapped[uuid.UUID | None]
    appointment_id: Mapped[uuid.UUID | None]
    waitlist_offer_id: Mapped[uuid.UUID | None]
    template_key: Mapped[str]
    # Outbox (migration 0008): placeholder values, remaining `[{channel, to}]`, due time.
    variables: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    fallback: Mapped[list[Any]] = mapped_column(server_default=text("'[]'"))
    sensitive: Mapped[bool] = _flag(False)
    send_after: Mapped[datetime] = mapped_column(server_default=NOW)
    unclear_replies: Mapped[int] = mapped_column(server_default=text("0"))  # migration 0009
    channel: Mapped[str] = _enum_col(Channel)
    language: Mapped[str | None]
    recipient: Mapped[str]
    status: Mapped[str] = _enum_col(NotificationStatus, "queued")
    provider_message_id: Mapped[str | None] = mapped_column(unique=True)
    error: Mapped[str | None]
    sent_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class InboxItem(Base):
    __tablename__ = "inbox_items"
    __table_args__ = (
        tenant_ref("client_id", "clients"),
        tenant_ref("appointment_id", "appointments"),
        tenant_ref("session_id", "sessions"),
        Index("inbox_items_open", "company_id", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    company_id: Mapped[uuid.UUID] = _company()
    kind: Mapped[str] = _enum_col(InboxItemKind)
    status: Mapped[str] = _enum_col(InboxItemStatus, "open")
    client_id: Mapped[uuid.UUID | None]
    appointment_id: Mapped[uuid.UUID | None]
    session_id: Mapped[uuid.UUID | None]
    summary: Mapped[str]
    closed_at: Mapped[datetime | None]
    closed_by_type: Mapped[str | None] = _enum_col(StaffActorType)
    closed_by_id: Mapped[str | None]
    close_note: Mapped[str | None]
    created_at: Mapped[datetime] = _created()
