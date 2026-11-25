"""T-P2-16: effective policy = service override ?? company default (SPEC 7)."""

from typing import Any

import pytest

from appointments.domain.policies import SERVICE_POLICY_FIELDS, effective_policy

COMPANY: dict[str, Any] = {
    "hold_minutes": 5,
    "min_lead_minutes": 120,
    "max_horizon_days": 60,
    "reminder_offsets_minutes": [1440, 120],
    "confirmation_deadline_minutes": 120,
    "deadline_policy": "keep_unconfirmed",
    "cancellation_cutoff_minutes": 120,
    "max_active_per_client_service": 2,
    "no_show_policy": {"window_months": 12},
    "waitlist_policy": {"offer_mode": "batch"},
    "slots_shown": 6,  # company-only field
}
OVERRIDES: dict[str, Any] = {
    "hold_minutes": 10,
    "min_lead_minutes": 0,  # falsy but set: must win
    "max_horizon_days": 365,
    "reminder_offsets_minutes": [],  # empty list is a real override: no reminders
    "confirmation_deadline_minutes": 30,
    "deadline_policy": "auto_cancel",
    "cancellation_cutoff_minutes": 1440,
    "max_active_per_client_service": 1,
    "no_show_policy": {"window_months": 6},
    "waitlist_policy": {"offer_mode": "broadcast"},
}


def test_T_P2_16_every_service_field_is_covered() -> None:
    assert set(SERVICE_POLICY_FIELDS) == set(OVERRIDES)


@pytest.mark.parametrize("field", sorted(OVERRIDES))
def test_T_P2_16_service_override_wins(field: str) -> None:
    service = {name: None for name in OVERRIDES} | {field: OVERRIDES[field]}
    policy = effective_policy(COMPANY, service)
    assert getattr(policy, field) == OVERRIDES[field]
    for other in set(OVERRIDES) - {field}:
        assert getattr(policy, other) == COMPANY[other], other


@pytest.mark.parametrize("field", sorted(OVERRIDES))
def test_T_P2_16_company_default_applies_without_override(field: str) -> None:
    policy = effective_policy(COMPANY, {name: None for name in OVERRIDES})
    assert getattr(policy, field) == COMPANY[field]


def test_T_P2_16_company_only_fields_are_not_overridable() -> None:
    policy = effective_policy(COMPANY, {"slots_shown": 99})
    assert not hasattr(policy, "slots_shown")
