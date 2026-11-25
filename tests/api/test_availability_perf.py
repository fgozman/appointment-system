"""T-P3-16 (slow): availability for one resource over 60 days answers in < 300 ms p95."""

import statistics
import time
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from tests.api.conftest import ApiTenant
from tests.integration import factories

TZ = ZoneInfo("Europe/Bucharest")
RUNS, WARMUP = 30, 3


async def _seed(tenant: ApiTenant) -> str:
    """One doctor, weekdays 08:00-20:00, 20-min slots, 300 active appointments and a few
    exceptions over the 60-day horizon."""
    conn, company = tenant.conn, tenant.company_id
    service = await factories.create_service(conn, company, duration_minutes=20)
    doctor = await factories.create_resource(conn, company)
    await factories.link_service_resource(conn, company, service, doctor)
    for weekday in range(1, 6):
        await factories.create_schedule_block(
            conn, company, doctor, weekday, 8 * 60, 20 * 60, date(2026, 1, 1)
        )
    client = await factories.create_client(conn, company)
    day, booked = date(2026, 3, 3), 0
    while booked < 300:
        if day.isoweekday() <= 5:
            for n in range(0, 36, 5):  # every fifth slot of the day
                start = datetime(day.year, day.month, day.day, 8, tzinfo=TZ) + timedelta(
                    minutes=20 * n
                )
                await factories.insert_appointment(
                    conn, company, service, doctor, client, start, start + timedelta(minutes=20)
                )
                booked += 1
        day += timedelta(days=1)
    for week in range(8):
        closed = datetime(2026, 3, 4, 12, tzinfo=TZ) + timedelta(weeks=week)
        await factories.create_schedule_exception(
            conn, company, "closed", closed, closed + timedelta(hours=2)
        )
        await factories.create_schedule_exception(
            conn,
            company,
            "extra_open",
            closed + timedelta(days=4),
            closed + timedelta(days=4, hours=3),
            resource_id=doctor,
        )
    return str(service)


@pytest.mark.slow
async def test_T_P3_16_availability_over_60_days_p95_under_300_ms(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    service = await _seed(tenant_a)
    params: dict[str, str | int] = {
        "service_id": service,
        "from": datetime(2026, 3, 2, 11, tzinfo=UTC).isoformat(),
        "to": (datetime(2026, 3, 2, 11, tzinfo=UTC) + timedelta(days=60)).isoformat(),
        "limit": 200,
    }
    headers = tenant_a.headers()
    timings = []
    for run in range(WARMUP + RUNS):
        started = time.perf_counter()
        response = await api.get("/v1/availability", params=params, headers=headers)
        elapsed = time.perf_counter() - started
        assert response.status_code == 200, response.text
        assert len(response.json()["slots"]) == 200
        if run >= WARMUP:
            timings.append(elapsed)
    p95 = statistics.quantiles(timings, n=20)[18]
    print(f"T-P3-16 p95 {p95 * 1000:.0f} ms, median {statistics.median(timings) * 1000:.0f} ms")
    assert p95 < 0.300, f"p95 {p95 * 1000:.0f} ms"
