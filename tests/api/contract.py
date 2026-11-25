"""Validate API responses against the generated OpenAPI document (AGENTS.md "Contract")."""

import re
from dataclasses import dataclass
from typing import Any

import httpx
from jsonschema import Draft202012Validator


class ContractViolation(AssertionError):
    pass


@dataclass(frozen=True)
class _Operation:
    method: str
    pattern: re.Pattern[str]
    template: str
    responses: dict[str, Any]


class OpenApiContract:
    def __init__(self, document: dict[str, Any]) -> None:
        self._components = document.get("components", {})
        self._operations: list[_Operation] = []
        for template, item in document["paths"].items():
            regex = "^" + re.sub(r"\{[^}]+\}", r"[^/]+", template) + "$"
            for method, operation in item.items():
                self._operations.append(
                    _Operation(method.upper(), re.compile(regex), template, operation["responses"])
                )
        self.checked: list[tuple[str, str, int]] = []

    def _operation(self, method: str, path: str) -> _Operation | None:
        matches = [o for o in self._operations if o.method == method and o.pattern.match(path)]
        # Prefer literal segments over parameters (`/by-reference/x` before `/{id}`).
        return min(matches, key=lambda o: o.template.count("{"), default=None)

    def validate(
        self, method: str, path: str, status: int, headers: httpx.Headers, body: bytes
    ) -> None:
        operation = self._operation(method, path)
        if operation is None:
            return  # unknown route: the 404/405 problem is checked elsewhere
        spec = operation.responses.get(str(status)) or operation.responses.get("default")
        where = f"{method} {operation.template} → {status}"
        if spec is None:
            raise ContractViolation(f"{where}: status not documented")
        self.checked.append((method, operation.template, status))
        content = spec.get("content")
        if not content:
            if body:
                raise ContractViolation(f"{where}: undocumented body")
            return
        media_type = headers.get("content-type", "").split(";")[0]
        if media_type not in content:
            raise ContractViolation(f"{where}: content type {media_type!r} not in {list(content)}")
        schema = {**content[media_type].get("schema", {}), "components": self._components}
        errors = sorted(
            Draft202012Validator(schema).iter_errors(httpx.Response(200, content=body).json()),
            key=lambda e: list(e.path),
        )
        if errors:
            raise ContractViolation(f"{where}: {errors[0].message} at {list(errors[0].path)}")

    def hook(self) -> Any:
        async def check(response: httpx.Response) -> None:
            await response.aread()
            request = response.request
            self.validate(
                request.method,
                request.url.path,
                response.status_code,
                response.headers,
                response.content,
            )

        return check
