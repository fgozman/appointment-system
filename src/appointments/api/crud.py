"""Shared pieces of the Admin catalogue routers."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any, Optional

from fastapi import Depends
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import page

Admin = Annotated[TenantContext, Depends(tenant("admin"))]
AdminOrStaff = Annotated[TenantContext, Depends(tenant("admin", "staff"))]
CatalogueReader = Annotated[TenantContext, Depends(tenant("admin", "booking", "conversation"))]


def partial(model: type[BaseModel]) -> type[BaseModel]:
    """A PATCH body: every field of `model` optional, unknown fields refused. The merged
    result is validated with `model` itself, so cross-field rules still apply."""
    fields: dict[str, Any] = {
        name: (Optional[field.annotation], None)  # noqa: UP045 - runtime type construction
        for name, field in model.model_fields.items()
    }
    return create_model(f"{model.__name__}Patch", __config__=ConfigDict(extra="forbid"), **fields)


def merge[M: BaseModel](model: type[M], current: dict[str, Any], patch: BaseModel) -> M:
    """`current` row overlaid with the fields the client sent, validated as a whole."""
    base = {name: current.get(name) for name in model.model_fields}
    try:
        return model.model_validate({**base, **patch.model_dump(exclude_unset=True)})
    except ValidationError as error:
        raise RequestValidationError(
            [{**e, "loc": ("body", *e["loc"])} for e in error.errors()]
        ) from None


def paged(
    rows: list[dict[str, Any]], limit: int, key: Callable[[dict[str, Any]], Any]
) -> dict[str, Any]:
    items, next_cursor = page(rows, limit, key)
    return {"items": items, "next_cursor": next_cursor}


if TYPE_CHECKING:  # pragma: no cover
    PatchModel = BaseModel
