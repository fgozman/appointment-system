"""Model registry (SPEC 12.3, 10.2 Admin): company rows override global rows per node."""

from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Path, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert

from appointments.api.crud import Admin
from appointments.db.models import ModelAssignment
from appointments.domain.policies import PositiveInt
from appointments.errors import not_found

router = APIRouter(prefix="/v1", tags=["admin"])

Node = Literal[
    "detect_language_fallback",
    "understand_message",
    "match_service_fallback",
    "answer_question",
    "classify_reply",
    "write_reply",
    "translate_pivot",
    "escalate",
    "handoff_summary",
    "translate_templates",
    "evaluation_judge",
]
Provider = Literal["anthropic", "bedrock", "vertex", "openai_compatible", "ollama"]
ModelName = Annotated[str, Field(min_length=1, max_length=200)]


class AssignmentFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Provider
    model: ModelName
    base_url: Annotated[str, Field(pattern=r"^https?://", max_length=500)] | None = None
    temperature: Annotated[Decimal, Field(ge=0, le=2, max_digits=3, decimal_places=2)] | None = None
    max_tokens: PositiveInt | None = None
    timeout_ms: PositiveInt | None = None
    fallback_model: ModelName | None = None
    escalation_model: ModelName | None = None

    @model_validator(mode="after")
    def _base_url_where_needed(self) -> Self:
        if self.provider == "openai_compatible" and self.base_url is None:
            raise ValueError("openai_compatible models need a base_url")
        return self


class Assignment(AssignmentFields):
    model_config = ConfigDict(extra="ignore")

    node: str
    source: Literal["company", "global"]

    @model_validator(mode="after")
    def _base_url_where_needed(self) -> Self:
        return self


class AssignmentList(BaseModel):
    items: list[Assignment]


def _out(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "source": "global" if row["company_id"] is None else "company"}


@router.get("/model-registry", response_model=AssignmentList)
async def effective_models(ctx: Admin) -> Any:
    """Per node, the company's row if any, else the global one."""
    query = select(ModelAssignment.__table__).where(
        or_(ModelAssignment.company_id.is_(None), ModelAssignment.company_id == ctx.company_id)
    )
    async with ctx.transaction() as conn:
        rows = [dict(r) for r in (await conn.execute(query)).mappings()]
    effective: dict[str, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: r["company_id"] is not None):
        effective[row["node"]] = row  # company rows sort last and win
    return {"items": [_out(effective[node]) for node in sorted(effective)]}


@router.put("/model-registry/{node}", response_model=Assignment)
async def assign_model(node: Annotated[Node, Path()], payload: AssignmentFields, ctx: Admin) -> Any:
    """Create or replace the company's override for the node."""
    if payload.provider in ctx.services.blocked_model_providers:
        raise RequestValidationError(
            [
                {
                    "loc": ("body", "provider"),
                    "msg": f"provider {payload.provider} is not allowed in this environment",
                    "type": "provider_not_allowed",
                }
            ]
        )
    now = ctx.clock.now()
    values = payload.model_dump() | {
        "company_id": ctx.company_id,
        "node": node,
        "created_at": now,
        "updated_at": now,
    }
    statement = insert(ModelAssignment).values(**values)
    upsert = statement.on_conflict_do_update(
        index_elements=["company_id", "node"],
        set_={k: statement.excluded[k] for k in (*AssignmentFields.model_fields, "updated_at")},
    ).returning(ModelAssignment.__table__)
    async with ctx.transaction() as conn:
        row = (await conn.execute(upsert)).mappings().one()
    return _out(dict(row))


@router.delete("/model-registry/{node}", status_code=204)
async def remove_override(node: Annotated[Node, Path()], ctx: Admin) -> Response:
    """Drop the company's override; the global assignment applies again."""
    statement = (
        delete(ModelAssignment)
        .where(ModelAssignment.company_id == ctx.company_id, ModelAssignment.node == node)
        .returning(ModelAssignment.id)
    )
    async with ctx.transaction() as conn:
        if (await conn.execute(statement)).first() is None:
            raise not_found()
    return Response(status_code=204)
