"""T-D-16: collected logs from a smoke run contain no phone numbers, emails, tokens or
message text (SPEC 13; DEPLOYMENT.md 13.1). Besides the smoke suite, a conversation turn
with a phone number and a marker sentence goes through the edge; every container's log
lines are then scanned (Loki on real staging)."""

import re
import uuid

import httpx
import pytest

from tests.deploy.docker import requires_docker
from tests.deploy.staging import StagingTarget

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]

PHONE = "+40721555123"
MARKER = f"Vreau o programare marti dimineata {uuid.uuid4().hex[:8]}"
PATTERNS = {
    "phone": re.compile(r"(?<![\w.])\+\d{8,15}\b|%2B\d{8,15}"),
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "jwt": re.compile(r"eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]+"),
    "api_key": re.compile(r"apk_(live|pub)_\w+"),
    "client_token": re.compile(r"ctk_\w{10,}"),
}
# Keycloak names its own bootstrap account and test-realm *configuration* at start-up;
# that is configuration, not data that passed through a request.
ALLOWED_EMAILS = {"smoke-admin@example.invalid"}


def test_T_D_16_logs_of_a_smoke_run_hold_no_personal_data(staging: StagingTarget) -> None:
    code, _ = staging.run_smoke()
    assert code == 0
    api_key = staging.smoke_env["SMOKE_API_KEY"]
    response = staging.get(  # GET first proves the key works through the edge
        "api", "/v1/me", headers={"Authorization": f"Bearer {api_key}"}
    )
    assert response.status_code == 200
    url, extra = staging.url("api", "/v1/sessions")
    with httpx.Client(verify=staging.verify(), timeout=60) as client:
        turn = client.post(
            url,
            headers={**extra.get("headers", {}), "Authorization": f"Bearer {api_key}"},
            extensions=extra.get("extensions"),
            json={
                "channel": "chat",
                "client": {"phone": PHONE, "email": "ana.pop@example.ro", "name": "Ana Pop"},
                "first_message": MARKER,
            },
        )
    assert turn.status_code == 201, turn.text

    logs = staging.logs()
    assert '"request completed"' in logs  # the API's access log is part of the scan
    assert re.search(r'"path": "/v1/sessions"', logs)
    assert len(logs) > 1000  # something was collected
    problems = {
        name: sorted(set(pattern.findall(logs)) - ALLOWED_EMAILS)
        for name, pattern in PATTERNS.items()
    }
    assert {name: found for name, found in problems.items() if found} == {}
    for text in (MARKER, "Ana Pop", "ana.pop", PHONE[1:], api_key):
        assert text not in logs
