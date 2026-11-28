"""T-P10-01 findings: company wall times (quiet hours, check-in/check-out) are documented as
`HH:MM[:SS]` and refuse a UTC offset, which the stored `time` would silently drop."""

import httpx
import pytest

from appointments.config import Settings
from appointments.main import create_app
from tests.api.conftest import ApiTenant

NIGHTS = {"name": "Room", "slot_type": "night_range", "check_out_time": "11:00"}


@pytest.mark.parametrize("value", ["21:00+02:00", "21:00:00Z", "21:00:00-01:30"])
async def test_T_P10_01_quiet_hours_with_an_offset_are_refused(
    api: httpx.AsyncClient, tenant_a: ApiTenant, value: str
) -> None:
    response = await api.patch(
        "/v1/company", headers=tenant_a.headers(), json={"quiet_hours_start": value}
    )
    assert response.status_code == 422
    assert "quiet_hours_start" in response.json()["errors"][0]["loc"]


async def test_T_P10_01_check_in_time_with_an_offset_is_refused(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    body = NIGHTS | {"check_in_time": "14:00+01:00"}
    response = await api.post("/v1/services", headers=tenant_a.headers(), json=body)
    assert response.status_code == 422


@pytest.mark.parametrize("value", ["14:00", "14:00:30"])
async def test_T_P10_01_wall_times_without_offset_are_accepted(
    api: httpx.AsyncClient, tenant_a: ApiTenant, value: str
) -> None:
    body = NIGHTS | {"check_in_time": value}
    response = await api.post("/v1/services", headers=tenant_a.headers(), json=body)
    assert response.status_code == 201, response.text


def test_T_P10_01_wall_times_are_documented_as_a_pattern(settings: Settings) -> None:
    schemas = create_app(settings).openapi()["components"]["schemas"]
    quiet = schemas["CompanySettings"]["properties"]["quiet_hours_start"]
    assert "format" not in quiet
    assert quiet["pattern"].startswith("^")
