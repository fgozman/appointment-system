"""T-D-14: two worker containers against one database send each due reminder once
(deployment-level re-run of SPEC T-P5-07: worker-1 and worker-2 of compose.staging.yml,
each polling as app_jobs with `FOR UPDATE SKIP LOCKED`)."""

import re
import time
import uuid

import pytest

from appointments.domain.reference_codes import generate_reference_code
from tests.deploy.docker import requires_docker
from tests.deploy.staging import StagingTarget
from tests.fakes.random import FakeRandomSource

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]

APPOINTMENTS = 400
WORKERS = ("worker-1", "worker-2")


def _seed(staging: StagingTarget) -> str:
    """A synthetic company whose APPOINTMENTS reminders are all due now."""
    slug = f"t-d-14-{uuid.uuid4().hex[:8]}"
    codes = [generate_reference_code(FakeRandomSource(i)) for i in range(APPOINTMENTS)]
    values = ", ".join(f"({i}, '{code}')" for i, code in enumerate(codes, start=1))
    staging.psql(f"""
        WITH co AS (
          INSERT INTO companies (name, slug, default_language, idp_organization_id)
          VALUES ('Reminder check', '{slug}', 'en', '{uuid.uuid4()}') RETURNING id
        ), svc AS (
          INSERT INTO services (company_id, name, slot_type, duration_minutes)
          SELECT id, 'Reminder check', 'interval', 30 FROM co RETURNING id
        ), res AS (
          INSERT INTO resources (company_id, kind, name, capacity)
          SELECT id, 'asset', 'Hall', {APPOINTMENTS} FROM co RETURNING id
        ), cl AS (
          INSERT INTO clients (company_id, phone_e164)
          SELECT co.id, '+40731' || lpad(g::text, 6, '0')
          FROM co, generate_series(1, {APPOINTMENTS}) g
          RETURNING id, company_id, phone_e164
        ), numbered AS (
          SELECT cl.*, right(phone_e164, 6)::int AS n FROM cl
        ), consent AS (
          INSERT INTO client_consents (company_id, client_id, channel, granted, source, recorded_at)
          SELECT company_id, id, 'whatsapp', true, 'test', now() FROM numbered
        ), ap AS (
          INSERT INTO appointments (company_id, service_id, resource_id, client_id,
                                    reference_code, status, created_via, period)
          SELECT n.company_id, svc.id, res.id, n.id, codes.code, 'booked', 'api',
                 tstzrange(now() + interval '2 hours', now() + interval '150 minutes', '[)')
          FROM numbered n JOIN (VALUES {values}) AS codes(n, code) ON codes.n = n.n, svc, res
          RETURNING id, company_id
        )
        INSERT INTO reminders (company_id, appointment_id, offset_minutes, send_at)
        SELECT company_id, id, 120, now() - interval '1 minute' FROM ap
    """)  # fmt: skip
    return slug


def _company_counts(staging: StagingTarget, slug: str) -> tuple[int, int, int]:
    """(pending reminders, sent reminders, reminder notifications) of the company."""
    row = staging.psql(f"""
        SELECT
          (SELECT count(*) FROM reminders r WHERE r.company_id = c.id AND r.status = 'pending'),
          (SELECT count(*) FROM reminders r WHERE r.company_id = c.id AND r.status = 'sent'),
          (SELECT count(*) FROM notifications n
             WHERE n.company_id = c.id AND n.template_key = 'reminder')
        FROM companies c WHERE c.slug = '{slug}'
    """)  # fmt: skip
    pending, sent, notified = (int(v) for v in row.split("|"))
    return pending, sent, notified


def _reminder_rows(staging: StagingTarget, worker: str) -> int:
    metrics = staging.compose(
        "exec", "-T", worker, "python", "-c",
        "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/metrics').read().decode())",
    )  # fmt: skip
    match = re.search(r'^appointments_worker_rows_total\{job="reminders"\} (\d+)', metrics, re.M)
    return int(match.group(1)) if match else 0


def test_T_D_14_two_worker_containers_send_each_due_reminder_once(
    staging: StagingTarget,
) -> None:
    # Both start polling at the same moment against the same due rows.
    staging.compose("stop", *WORKERS, timeout=120)
    slug = _seed(staging)
    staging.compose("start", *WORKERS, timeout=120)
    before = dict.fromkeys(WORKERS, 0)  # counters restart with the containers
    deadline = time.monotonic() + 180
    while _company_counts(staging, slug)[0] and time.monotonic() < deadline:
        time.sleep(2)
    pending, sent, notified = _company_counts(staging, slug)
    assert (pending, sent) == (0, APPOINTMENTS)
    assert notified == APPOINTMENTS  # one reminder message per appointment, never two
    duplicates = staging.psql(f"""
        SELECT count(*) FROM (
          SELECT n.appointment_id FROM notifications n JOIN companies c ON c.id = n.company_id
          WHERE c.slug = '{slug}' AND n.template_key = 'reminder'
          GROUP BY n.appointment_id HAVING count(*) > 1) d
    """)  # fmt: skip
    assert duplicates == "0"
    done = {worker: _reminder_rows(staging, worker) - before[worker] for worker in WORKERS}
    assert sum(done.values()) == APPOINTMENTS
    assert all(count > 0 for count in done.values()), done  # both containers took part
