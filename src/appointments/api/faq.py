"""FAQ entries for the answer node (SPEC 10.2 Admin, 12.1)."""

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from appointments.api.crud import Admin, merge, paged, partial
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import FaqEntry as FaqRow
from appointments.domain.policies import Language
from appointments.services import crud

router = APIRouter(prefix="/v1", tags=["admin"])


class FaqFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, Field(min_length=1, max_length=2000)]
    answer: Annotated[str, Field(min_length=1, max_length=10000)]
    language: Language


class FaqEntry(FaqFields):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    created_at: datetime
    updated_at: datetime


if TYPE_CHECKING:
    FaqPatch = BaseModel
else:
    FaqPatch = partial(FaqFields)


@router.get("/faq-entries", response_model=Page[FaqEntry])
async def list_faq_entries(
    ctx: Admin, language: str | None = None, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    after = decode_cursor(cursor, (datetime, UUID))
    filters = [FaqRow.language == language] if language else []
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, FaqRow, ("created_at", "id"), limit + 1, after, *filters)
    return paged(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))


@router.post("/faq-entries", response_model=FaqEntry, status_code=201)
async def create_faq_entry(payload: FaqFields, ctx: Admin) -> Any:
    now = ctx.clock.now()
    values = payload.model_dump() | {
        "company_id": ctx.company_id,
        "created_at": now,
        "updated_at": now,
    }
    async with ctx.transaction() as conn:
        return await crud.create(conn, FaqRow, values)


@router.patch("/faq-entries/{entry_id}", response_model=FaqEntry)
async def patch_faq_entry(entry_id: UUID, patch: FaqPatch, ctx: Admin) -> Any:
    async with ctx.transaction() as conn:
        merged = merge(FaqFields, await crud.get(conn, FaqRow, entry_id), patch)
        return await crud.change(
            conn, FaqRow, entry_id, merged.model_dump() | {"updated_at": ctx.clock.now()}
        )


@router.delete("/faq-entries/{entry_id}", status_code=204)
async def delete_faq_entry(entry_id: UUID, ctx: Admin) -> Response:
    async with ctx.transaction() as conn:
        await crud.remove(conn, FaqRow, entry_id)
    return Response(status_code=204)
