"""Template translation job (SPEC 9, 10.2 Admin, T-P9-05): unapproved drafts per language
from the `translate_templates` model.

For each (key, channel) the source is the company's approved template in its default
language, else the built-in English default. A target language that already has an approved
template is skipped without a model call; an unapproved draft is replaced. A translation is
kept only with exactly the source's placeholders (and a subject on email). Drafts are never
sent: rendering uses approved templates only. Model calls run outside any transaction.
"""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Company, MessageTemplate
from appointments.domain import templates
from appointments.domain.templates import Template
from appointments.ports.chat_model import (
    ChatModelFactory,
    InvalidModelOutputError,
    ModelUnavailableError,
)

NODE = "translate_templates"
SOURCE_FALLBACK_LANGUAGE = "en"  # the built-in defaults
MAX_SUBJECT, MAX_BODY = 300, 10000
SYSTEM = (
    "You translate message templates of an appointment booking service from the language "
    "'{source}' to the language '{target}' (ISO 639 codes). Keep every placeholder written "
    "in double braces, like {{{{service}}}}, exactly as it is: same name, untranslated, "
    "each one kept. Keep numbers, reply keywords and links. Return the translated subject "
    "(null when the template has none) and body."
)


class TranslatedTemplate(BaseModel):
    subject: str | None = None
    body: str = Field(min_length=1)


@dataclass(frozen=True)
class Target:
    key: str
    channel: str
    language: str


@dataclass(frozen=True)
class Source:
    language: str
    template: Template


@dataclass(frozen=True)
class Plan:
    """What the job reads in one transaction before any model call."""

    company_id: uuid.UUID
    sources: dict[tuple[str, str], Source]
    approved: set[Target]


@dataclass(frozen=True)
class Skipped:
    target: Target
    reason: str


async def plan(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    keys: Sequence[str],
    channels: Sequence[str],
    languages: Sequence[str],
) -> Plan:
    default_language: str = (
        await conn.scalar(select(Company.default_language).where(Company.id == company_id))
        or SOURCE_FALLBACK_LANGUAGE
    )
    rows = await conn.execute(
        select(MessageTemplate).where(
            MessageTemplate.key.in_(keys),
            MessageTemplate.channel.in_(channels),
            MessageTemplate.language.in_([default_language, *languages]),
            MessageTemplate.approved.is_(True),
        )
    )
    sources = {
        (key, channel): Source(SOURCE_FALLBACK_LANGUAGE, templates.default_template(key, channel))
        for key in keys
        for channel in channels
    }
    approved = set()
    for row in rows.mappings():
        if row["language"] == default_language:
            template = Template(row["subject"], row["body"], row["whatsapp_template_name"])
            sources[(row["key"], row["channel"])] = Source(default_language, template)
        if row["language"] in languages:
            approved.add(Target(row["key"], row["channel"], row["language"]))
    return Plan(company_id, sources, approved)


async def translate(
    plan: Plan, targets: Sequence[Target], models: ChatModelFactory
) -> tuple[list[tuple[Target, Template]], list[Skipped]]:
    drafts: list[tuple[Target, Template]] = []
    skipped: list[Skipped] = []
    for target in targets:
        source = plan.sources[(target.key, target.channel)]
        if target.language == source.language:
            skipped.append(Skipped(target, "same_language"))
        elif target in plan.approved:
            skipped.append(Skipped(target, "approved_exists"))
        else:
            result = await _translate_one(plan.company_id, source, target, models)
            if isinstance(result, str):
                skipped.append(Skipped(target, result))
            else:
                drafts.append((target, result))
    return drafts, skipped


async def _translate_one(
    company_id: uuid.UUID, source: Source, target: Target, models: ChatModelFactory
) -> Template | str:
    """The draft, or why there is none."""
    system = SYSTEM.format(source=source.language, target=target.language)
    user = json.dumps({"subject": source.template.subject, "body": source.template.body})
    try:
        model = await models.for_node(NODE, company_id)
        answer = await model.structured(TranslatedTemplate, system, user)
    except ModelUnavailableError:
        return "model_unavailable"
    except (InvalidModelOutputError, ValidationError):
        return "invalid_output"
    return _checked(source.template, target, answer)


def _checked(source: Template, target: Target, answer: TranslatedTemplate) -> Template | str:
    subject = answer.subject if target.channel == "email" else None
    if target.channel == "email" and not subject:
        return "invalid_output"
    draft = Template(subject, answer.body, source.whatsapp_template_name)
    if templates.used_placeholders(draft) != templates.used_placeholders(source):
        return "placeholders_changed"
    if len(draft.body) > MAX_BODY or len(subject or "") > MAX_SUBJECT:
        return "invalid_output"
    return draft


async def save(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    drafts: Sequence[tuple[Target, Template]],
    now: datetime,
) -> tuple[list[dict[str, Any]], list[Skipped]]:
    """Inserts or replaces unapproved drafts; a template approved meanwhile is kept."""
    saved: list[dict[str, Any]] = []
    skipped: list[Skipped] = []
    for target, draft in drafts:
        statement = insert(MessageTemplate).values(
            company_id=company_id,
            key=target.key,
            channel=target.channel,
            language=target.language,
            subject=draft.subject,
            body=draft.body,
            whatsapp_template_name=draft.whatsapp_template_name,
            approved=False,
            created_at=now,
            updated_at=now,
        )
        upsert = statement.on_conflict_do_update(
            index_elements=["company_id", "key", "channel", "language"],
            set_={
                name: statement.excluded[name]
                for name in ("subject", "body", "whatsapp_template_name", "updated_at")
            },
            where=MessageTemplate.approved.is_(False),
        ).returning(MessageTemplate.__table__)
        row = (await conn.execute(upsert)).mappings().one_or_none()
        if row is None:
            skipped.append(Skipped(target, "approved_exists"))
        else:
            saved.append(dict(row))
    return saved, skipped
