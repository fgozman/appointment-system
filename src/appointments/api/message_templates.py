"""Message templates per key, channel and language (SPEC 9, 10.2 Admin)."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.dialects.postgresql import insert

from appointments.api.crud import Admin, paged
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import MessageTemplate as TemplateRow
from appointments.domain import templates
from appointments.domain.policies import Language
from appointments.domain.templates import TemplateKey
from appointments.services import crud
from appointments.services import template_translation as translation

router = APIRouter(prefix="/v1", tags=["admin"])

Channel = Literal["whatsapp", "sms", "email", "chat", "api"]
MessageChannel = Literal["whatsapp", "sms", "email"]


class TemplateFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: TemplateKey
    channel: Channel
    language: Language
    subject: Annotated[str, Field(min_length=1, max_length=300)] | None = None
    body: Annotated[str, Field(min_length=1, max_length=10000)]
    whatsapp_template_name: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,512}$")] | None = None
    approved: bool = True

    @model_validator(mode="after")
    def _channel_rules(self) -> Self:
        if self.channel == "email" and self.subject is None:
            raise ValueError("email templates need a subject")
        if self.whatsapp_template_name is not None and self.channel != "whatsapp":
            raise ValueError("whatsapp_template_name applies to WhatsApp templates only")
        used = templates.used_placeholders(templates.Template(self.subject, self.body))
        unknown = sorted(used - templates.placeholders_for(self.key))
        if unknown:
            raise ValueError(f"unknown placeholders: {', '.join(unknown)}")
        return self


class MessageTemplate(TemplateFields):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def _channel_rules(self) -> Self:
        return self


@router.get("/message-templates", response_model=Page[MessageTemplate])
async def list_templates(
    ctx: Admin,
    key: TemplateKey | None = None,
    channel: Channel | None = None,
    language: str | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    after = decode_cursor(cursor, (str, str, str, UUID))
    filters = [
        column == value
        for column, value in (
            (TemplateRow.key, key),
            (TemplateRow.channel, channel),
            (TemplateRow.language, language),
        )
        if value is not None
    ]
    order = ("key", "channel", "language", "id")
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, TemplateRow, order, limit + 1, after, *filters)
    return paged(rows, limit, lambda r: (r["key"], r["channel"], r["language"], r["id"]))


@router.put("/message-templates", response_model=MessageTemplate)
async def upsert_template(payload: TemplateFields, ctx: Admin) -> Any:
    """Create or replace the template for (key, channel, language)."""
    now = ctx.clock.now()
    values = payload.model_dump() | {
        "company_id": ctx.company_id,
        "created_at": now,
        "updated_at": now,
    }
    statement = insert(TemplateRow).values(**values)
    upsert = statement.on_conflict_do_update(
        index_elements=["company_id", "key", "channel", "language"],
        set_={
            name: statement.excluded[name]
            for name in ("subject", "body", "whatsapp_template_name", "approved", "updated_at")
        },
    ).returning(TemplateRow.__table__)
    async with ctx.transaction() as conn:
        row = (await conn.execute(upsert)).mappings().one()
    return dict(row)


class TranslationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    languages: Annotated[list[Language], Field(min_length=1, max_length=20)]
    keys: Annotated[list[TemplateKey], Field(min_length=1)] | None = Field(
        default=None, description="Default: every template key"
    )
    channels: Annotated[list[MessageChannel], Field(min_length=1)] | None = Field(
        default=None, description="Default: whatsapp, sms and email"
    )


class SkippedTranslation(BaseModel):
    key: TemplateKey
    channel: MessageChannel
    language: str
    reason: Literal[
        "same_language",
        "approved_exists",
        "model_unavailable",
        "invalid_output",
        "placeholders_changed",
    ]


class TranslationResult(BaseModel):
    items: list[MessageTemplate]
    skipped: list[SkippedTranslation]


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


@router.post("/message-templates/translate", response_model=TranslationResult)
async def translate_templates(payload: TranslationRequest, ctx: Admin) -> Any:
    """Unapproved drafts per language (T-P9-05), translated by the `translate_templates`
    model from the company's approved template in its default language, else the built-in
    English one. Approved templates are never replaced; drafts keep the source's
    placeholders; skipped ones say why."""
    keys = _unique(list(payload.keys or templates.TEMPLATE_KEYS))
    channels = _unique(list(payload.channels or templates.CHANNELS))
    languages = _unique(payload.languages)
    targets = [
        translation.Target(key, channel, language)
        for language in languages
        for key in keys
        for channel in channels
    ]
    async with ctx.transaction() as conn:
        plan = await translation.plan(conn, ctx.company_id, keys, channels, languages)
    drafts, skipped = await translation.translate(plan, targets, ctx.services.chat_models)
    async with ctx.transaction() as conn:
        saved, raced = await translation.save(conn, ctx.company_id, drafts, ctx.clock.now())
    return {
        "items": saved,
        "skipped": [{**vars(s.target), "reason": s.reason} for s in [*skipped, *raced]],
    }
