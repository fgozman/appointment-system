"""T-D-11: the smoke suite passes on staging: health and ready; OIDC discovery; a token for
the test user of the test realm; a hold and a booking for the synthetic company with its
API key; the booking's reminder rows; the cancellation (scripts/smoke_test.py)."""

import pytest

from tests.deploy.docker import requires_docker
from tests.deploy.staging import StagingTarget

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]

CHECKS = [
    "health", "ready", "oidc", "token", "catalogue",
    "hold_and_book", "reminders", "cancel", "reminders_cancelled",
]  # fmt: skip


def test_T_D_11_smoke_suite_passes(staging: StagingTarget) -> None:
    code, results = staging.run_smoke()
    assert [r for r in results if not r["ok"]] == []
    assert [r["check"] for r in results] == CHECKS
    assert code == 0


def test_T_D_11_smoke_suite_is_repeatable(staging: StagingTarget) -> None:
    """Deploys run it again and again: the catalogue is reused, a new slot is booked."""
    assert staging.run_smoke()[0] == 0
    assert staging.run_smoke()[0] == 0


def test_T_D_11_smoke_suite_fails_on_a_wrong_api_key(staging: StagingTarget) -> None:
    code, results = staging.run_smoke({"SMOKE_API_KEY": "apk_live_wrong"})
    assert code == 1
    assert results[-1] == {**results[-1], "check": "catalogue", "ok": False}
    assert "apk_live_wrong" not in str(results)
