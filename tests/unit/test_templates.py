"""T-P5-01: templates render placeholders; times in the company zone with the zone name;
sensitive services use generic wording on SMS (and WhatsApp lock-screen previews)."""

from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from appointments.domain.templates import (
    CHANNELS,
    TEMPLATE_KEYS,
    Template,
    default_template,
    fee_text,
    local_time,
    placeholders_for,
    render,
    used_placeholders,
)

TZ = ZoneInfo("Europe/Bucharest")
VALUES = {
    "company": "Clinica Sud",
    "service": "Urology consultation",
    "resource": "Dr. Ionescu (urology)",
    "start_local": "2026-03-03 09:00",
    "time_zone": "Europe/Bucharest",
    "reference_code": "APT-7K3Q9M",
}


def test_T_P5_01_placeholders_are_replaced() -> None:
    template = Template(
        subject="{{company}}: {{reference_code}}",
        body="{{service}} on {{start_local}} ({{ time_zone }}) with {{resource}}",
    )
    rendered = render(template, VALUES, key="booking_confirmed", channel="email", language="en")
    assert rendered.subject == "Clinica Sud: APT-7K3Q9M"
    assert rendered.body == (
        "Urology consultation on 2026-03-03 09:00 (Europe/Bucharest) with Dr. Ionescu (urology)"
    )


def test_T_P5_01_missing_values_render_empty() -> None:
    rendered = render(Template(None, "[{{fee}}]"), {}, key="reminder", channel="sms", language="en")
    assert rendered.body == "[]"


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 3, 3, 7, 0, tzinfo=UTC), "2026-03-03 09:00"),  # winter, UTC+2
        (datetime(2026, 3, 29, 7, 0, tzinfo=UTC), "2026-03-29 10:00"),  # after the DST change
        (datetime(2026, 10, 25, 7, 0, tzinfo=UTC), "2026-10-25 09:00"),  # back to UTC+2
    ],
)
def test_T_P5_01_times_shown_in_the_company_zone(moment: datetime, expected: str) -> None:
    assert local_time(moment, TZ) == expected


def test_T_P5_01_every_default_names_the_time_zone_next_to_the_time() -> None:
    for key in ("booking_confirmed", "reminder", "rescheduled", "cancelled_by_client"):
        for channel in CHANNELS:
            template = default_template(key, channel)
            assert "{{start_local}} ({{time_zone}})" in template.body, (key, channel)


@pytest.mark.parametrize(("channel", "generic"), [("sms", True), ("whatsapp", True)])
def test_T_P5_01_sensitive_service_generic_on_sms_and_whatsapp(channel: str, generic: bool) -> None:
    template = Template(None, "Your {{service}} with {{resource}} is at {{start_local}}")
    rendered = render(
        template, VALUES, key="reminder", channel=channel, language="en", sensitive=True
    )
    assert "Urology" not in rendered.body
    assert "urology" not in rendered.body
    assert rendered.body == "Your appointment with appointment is at 2026-03-03 09:00"
    assert all("rology" not in v for v in rendered.variables.values())


def test_T_P5_01_sensitive_wording_follows_the_language() -> None:
    rendered = render(
        Template(None, "{{service}}"),
        VALUES,
        key="reminder",
        channel="sms",
        language="ro",
        sensitive=True,
    )
    assert rendered.body == "programare"


def test_T_P5_01_sensitive_service_keeps_details_by_email() -> None:
    rendered = render(
        Template("s", "{{service}}"),
        VALUES,
        key="reminder",
        channel="email",
        language="en",
        sensitive=True,
    )
    assert rendered.body == "Urology consultation"


def test_T_P5_01_whatsapp_uses_the_approved_template_name_and_variables() -> None:
    template = Template(None, "{{service}} at {{start_local}}", whatsapp_template_name="rem_v2")
    rendered = render(template, VALUES, key="reminder", channel="whatsapp", language="en")
    assert rendered.whatsapp_template_name == "rem_v2"
    assert rendered.variables == {
        "service": "Urology consultation",
        "start_local": "2026-03-03 09:00",
    }
    default = render(
        Template(None, "{{company}}"), VALUES, key="reminder", channel="whatsapp", language="en"
    )
    assert default.whatsapp_template_name == "reminder"


def test_T_P5_01_key_specific_placeholders() -> None:
    assert {"code", "code_minutes"} <= placeholders_for("verification_code")
    assert "code" not in placeholders_for("reminder")
    assert {"alert_kind", "summary", "client_contact"} <= placeholders_for("staff_alert")
    assert "agenda" in placeholders_for("daily_agenda")


def test_T_P5_01_builtin_defaults_cover_every_key_and_channel() -> None:
    for key in TEMPLATE_KEYS:
        for channel in CHANNELS:
            template = default_template(key, channel)
            assert template.body
            assert (template.subject is not None) == (channel == "email"), (key, channel)
            assert used_placeholders(template) <= placeholders_for(key), (key, channel)


def test_T_P5_01_fee_text() -> None:
    assert fee_text(Decimal("150.00"), "RON") == "150.00 RON"
    assert fee_text(None, None) == ""


@pytest.mark.parametrize("channel", ["sms", "whatsapp"])
def test_T_P8_12_waitlist_offer_says_how_to_answer_by_message(channel: str) -> None:
    assert default_template("waitlist_offer", channel).body.endswith(
        "Reply 1 to accept, 2 to decline."
    )
    assert "Reply 1" not in default_template("waitlist_offer", "email").body
