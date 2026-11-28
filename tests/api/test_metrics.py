"""T-D-15 (wiring): the metrics the alert rules of DEPLOYMENT.md 13.2 read are emitted.

API `/metrics` (port 8000, private: never routed by the edge): requests and latency per
route template, model calls per node and outcome, escalations, notification statuses from
callbacks. Worker `/metrics` (port 9100): rows and failures per job, notification sends per
channel and status, dead-lettered webhooks, and the lag of due reminders and waitlist offers.
"""

import re
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import text

from appointments.observability import metrics
from appointments.worker.metrics import render
from appointments.worker.runner import Worker
from tests.api.booking import TUESDAY, Desk, commit, desk, held, local
from tests.api.conversation import Chat, chat
from tests.fakes.clock import FakeClock
from tests.fakes.messaging import FakeMessaging

__all__ = ["chat", "desk"]


def _value(body: str, name: str, **labels: str) -> float:
    """The sample `name{labels}` of a Prometheus text body (0 when absent)."""
    wanted = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    pattern = re.compile(rf"^{re.escape(name)}(?:\{{(.*)\}})? (\S+)$", re.MULTILINE)
    for found, value in pattern.findall(body):
        if ",".join(sorted(found.split(","))) == wanted or (not found and not wanted):
            return float(value)
    return 0.0


async def _metrics(api: httpx.AsyncClient) -> str:
    response = await api.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    return response.text


async def test_T_D_15_api_counts_requests_and_latency_per_route_template(
    api: httpx.AsyncClient, desk: Desk
) -> None:
    labels = {"method": "GET", "route": "/v1/appointments/{appointment_id}", "status": "401"}
    before = _value(await _metrics(api), "appointments_http_requests_total", **labels)
    await api.get("/v1/appointments/7c1f8a7e-0000-4000-8000-000000000000")
    await api.get("/nowhere/at/all")

    body = await _metrics(api)
    assert _value(body, "appointments_http_requests_total", **labels) == before + 1
    unmatched = {"method": "GET", "route": "unmatched", "status": "404"}
    assert _value(body, "appointments_http_requests_total", **unmatched) >= 1
    bucket = {"method": "GET", "route": "/v1/appointments/{appointment_id}", "le": "+Inf"}
    assert _value(body, "appointments_http_request_duration_seconds_bucket", **bucket) >= 1
    assert "7c1f8a7e" not in body  # templates, never raw paths
    assert 'le="0.3"' in body
    assert 'le="1.0"' in body  # the SPEC 13 targets are bucket bounds


async def test_T_D_15_metrics_endpoint_is_not_in_the_openapi_document(
    api: httpx.AsyncClient,
) -> None:
    document = (await api.get("/openapi.json")).json()
    assert "/metrics" not in document["paths"]


async def test_T_D_15_model_calls_and_escalations_are_counted(
    api: httpx.AsyncClient, chat: Chat
) -> None:
    calls = {"node": "understand_message", "outcome": "unavailable"}
    escalations = {"node": "understand_message"}
    body = await _metrics(api)
    before = (
        _value(body, "appointments_model_calls_total", **calls),
        _value(body, "appointments_model_escalations_total", **escalations),
    )
    await chat.start(language="en")
    chat.models.unavailable.add("understand_message")
    await chat.say("something odd")

    body = await _metrics(api)
    # the node's model and its escalation were both unavailable
    assert _value(body, "appointments_model_calls_total", **calls) == before[0] + 2
    assert _value(body, "appointments_model_escalations_total", **escalations) == before[1] + 1


async def test_T_D_15_worker_counts_notification_sends_per_channel_and_status(
    api: httpx.AsyncClient, desk: Desk, worker: Worker, messaging: FakeMessaging
) -> None:
    def sends(channel: str, status: str) -> float:
        return _value(
            render(worker), "appointments_notifications_total", channel=channel, status=status
        )

    before = sends("sms", "failed"), sends("email", "sent")
    messaging.fail("sms")
    hold_id = await held(
        api, desk, local(TUESDAY, 10), client={"phone": "+40722000333", "email": "a@b.ro"}
    )
    booked = await commit(api, desk, hold_id, consents=["sms", "email"], preferred_channel="sms")
    assert booked.status_code == 201, booked.text

    await worker.run_once()

    assert (sends("sms", "failed"), sends("email", "sent")) == (before[0] + 1, before[1] + 1)


async def test_T_D_15_worker_reports_the_lag_of_due_reminders_and_offers(
    desk: Desk, worker: Worker, clock: FakeClock
) -> None:
    appointment = await desk.booked(local(TUESDAY, 10))
    await desk.conn.execute(
        text(
            "INSERT INTO reminders (company_id, appointment_id, offset_minutes, send_at) "
            "VALUES (:c, :a, 1440, :at)"
        ),
        {"c": desk.tenant.company_id, "a": appointment, "at": clock.now() - timedelta(minutes=3)},
    )

    lag = await worker.measure_lag()

    assert lag["reminders"] == 180.0
    assert lag["waitlist_offers"] == 0.0
    assert _value(render(worker), "appointments_worker_due_lag_seconds", queue="reminders") == 180.0


async def test_T_D_15_dead_lettered_webhooks_are_counted() -> None:
    before = metrics.WEBHOOK_DEAD_LETTERS.value()
    metrics.WEBHOOK_DEAD_LETTERS.inc()
    body = metrics.REGISTRY.render()
    assert _value(body, "appointments_webhook_dead_letters_total") == before + 1


def test_T_D_15_registry_renders_counters_histograms_and_gauges() -> None:
    registry = metrics.Registry()
    counter = registry.counter("t_total", "Things.", ("kind",))
    histogram = registry.histogram("t_seconds", "Time.", ("kind",), (0.1, 1.0))
    gauge = registry.gauge("t_lag_seconds", "Lag.", ("job",))
    counter.inc(kind="a")
    histogram.observe(0.5, kind="a")
    gauge.set(4.0, job="x")
    body = registry.render()
    lines: dict[str, Any] = {}
    for line in body.splitlines():
        if not line.startswith("#"):
            name, value = line.rsplit(" ", 1)
            lines[name] = float(value)
    assert lines['t_total{kind="a"}'] == 1
    assert lines['t_seconds_bucket{kind="a",le="0.1"}'] == 0
    assert lines['t_seconds_bucket{kind="a",le="1.0"}'] == 1
    assert lines['t_seconds_bucket{kind="a",le="+Inf"}'] == 1
    assert lines['t_seconds_count{kind="a"}'] == 1
    assert lines['t_seconds_sum{kind="a"}'] == 0.5
    assert lines['t_lag_seconds{job="x"}'] == 4
    assert "# TYPE t_seconds histogram" in body
    assert counter.value(kind="a") == 1
