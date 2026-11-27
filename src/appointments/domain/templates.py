"""Message templates (SPEC 9): placeholders, rendering, sensitive wording, built-in defaults.

A template is looked up per company, key, channel and language; when a company has none,
the built-in English default below is used, so every message can always be rendered.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, get_args
from zoneinfo import ZoneInfo

TemplateKey = Literal[
    "booking_confirmed",
    "reminder",
    "confirmation_received",
    "cancelled_by_client",
    "auto_cancelled",
    "rescheduled",
    "changed_by_company",
    "waitlist_joined",
    "waitlist_offer",
    "waitlist_offer_taken",
    "waitlist_expired",
    "verification_code",
    "staff_alert",
    "daily_agenda",
    "past_cutoff",
    "reschedule_requested",
    "which_appointment",
]
Channel = Literal["whatsapp", "sms", "email"]
TEMPLATE_KEYS: tuple[str, ...] = get_args(TemplateKey)
CHANNELS: tuple[str, ...] = get_args(Channel)

COMMON_PLACEHOLDERS = frozenset(
    {
        "company",
        "service",
        "resource",
        "start_local",
        "time_zone",
        "location",
        "fee",
        "reference_code",
        "cancel_link",
        "reschedule_link",
        "offer_deadline",
    }
)
KEY_PLACEHOLDERS: Mapping[str, frozenset[str]] = {
    "verification_code": frozenset({"code", "code_minutes"}),
    "staff_alert": frozenset({"alert_kind", "summary", "client_contact"}),
    "daily_agenda": frozenset({"agenda"}),
    "which_appointment": frozenset({"appointments"}),
    "waitlist_joined": frozenset({"waitlist_from", "waitlist_until"}),
    "waitlist_expired": frozenset({"waitlist_from", "waitlist_until"}),
}
# Placeholders that would reveal a sensitive service (a specialty) on SMS or a lock screen.
SENSITIVE_PLACEHOLDERS = frozenset({"service", "resource"})
GENERIC_WORDING = {"en": "appointment", "ro": "programare"}
PREVIEW_CHANNELS = frozenset({"sms", "whatsapp"})

_PLACEHOLDER = re.compile(r"\{\{\s*([^}\s]+)\s*\}\}")


@dataclass(frozen=True)
class Template:
    subject: str | None
    body: str
    whatsapp_template_name: str | None = None


@dataclass(frozen=True)
class Rendered:
    subject: str | None
    body: str
    whatsapp_template_name: str | None
    variables: dict[str, str]  # placeholder values used by the body (WhatsApp templates)


def placeholders_for(key: str) -> frozenset[str]:
    return COMMON_PLACEHOLDERS | KEY_PLACEHOLDERS.get(key, frozenset())


def used_placeholders(template: Template) -> set[str]:
    return set(_PLACEHOLDER.findall(template.body + (template.subject or "")))


def generic_wording(language: str) -> str:
    return GENERIC_WORDING.get(language.split("-")[0], GENERIC_WORDING["en"])


def render(
    template: Template,
    values: Mapping[str, str],
    *,
    key: str,
    channel: str,
    language: str,
    sensitive: bool = False,
) -> Rendered:
    """Missing values render empty. A `sensitive` service shows only generic wording for
    service and resource on SMS and WhatsApp."""
    shown = dict(values)
    if sensitive and channel in PREVIEW_CHANNELS:
        for name in SENSITIVE_PLACEHOLDERS:
            shown[name] = generic_wording(language)

    def fill(text: str) -> str:
        return _PLACEHOLDER.sub(lambda m: shown.get(m.group(1), ""), text)

    used = dict.fromkeys(_PLACEHOLDER.findall(template.body))
    return Rendered(
        subject=None if template.subject is None else fill(template.subject),
        body=fill(template.body),
        whatsapp_template_name=(
            (template.whatsapp_template_name or key) if channel == "whatsapp" else None
        ),
        variables={name: shown.get(name, "") for name in used},
    )


def local_time(moment: datetime, tz: ZoneInfo) -> str:
    """`2026-03-03 09:00`: wall time in the company zone (BR-06; the zone is named apart)."""
    return moment.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def fee_text(amount: Decimal | None, currency: str | None) -> str:
    return "" if amount is None or currency is None else f"{amount:.2f} {currency}"


# --- Built-in English defaults ---------------------------------------------------------------

_WHEN = "{{start_local}} ({{time_zone}})"
_DETAILS = f"{{{{service}}}} with {{{{resource}}}} on {_WHEN}"
_SUBJECTS = {
    "booking_confirmed": "{{company}}: booking {{reference_code}} confirmed",
    "reminder": "{{company}}: reminder for {{reference_code}}",
    "confirmation_received": "{{company}}: thank you",
    "cancelled_by_client": "{{company}}: {{reference_code}} cancelled",
    "auto_cancelled": "{{company}}: {{reference_code}} cancelled",
    "rescheduled": "{{company}}: {{reference_code}} rescheduled",
    "changed_by_company": "{{company}}: your appointment changed",
    "waitlist_joined": "{{company}}: you are on the waitlist",
    "waitlist_offer": "{{company}}: a slot is free",
    "waitlist_offer_taken": "{{company}}: the slot was taken",
    "waitlist_expired": "{{company}}: waitlist ended",
    "verification_code": "{{company}}: your verification code",
    "staff_alert": "{{company}}: {{alert_kind}}",
    "daily_agenda": "{{company}}: tomorrow's agenda",
    "past_cutoff": "{{company}}: {{reference_code}}",
    "reschedule_requested": "{{company}}: reschedule {{reference_code}}",
    "which_appointment": "{{company}}: which appointment?",
}
_BODIES = {
    "booking_confirmed": (
        f"{{{{company}}}}: booking {{{{reference_code}}}} confirmed: {_DETAILS}. "
        "{{location}} {{fee}} Cancel: {{cancel_link}}"
    ),
    "reminder": f"{{{{company}}}}: reminder: {_DETAILS} ({{{{reference_code}}}}).",
    "confirmation_received": "{{company}}: thank you, {{reference_code}} is confirmed.",
    "cancelled_by_client": (f"{{{{company}}}}: {{{{reference_code}}}} ({_DETAILS}) is cancelled."),
    "auto_cancelled": (
        f"{{{{company}}}}: {{{{reference_code}}}} ({_DETAILS}) was cancelled because it was "
        "not confirmed in time."
    ),
    "rescheduled": f"{{{{company}}}}: {{{{reference_code}}}} is now {_DETAILS}.",
    "changed_by_company": (
        f"{{{{company}}}} had to change {{{{reference_code}}}} ({_DETAILS}). "
        "Reschedule: {{reschedule_link}}"
    ),
    "waitlist_joined": (
        "{{company}}: you are on the waitlist for {{service}} from {{waitlist_from}} to "
        "{{waitlist_until}} ({{time_zone}}). It stays active until {{waitlist_until}}; "
        "to leave it, contact {{company}}."
    ),
    "waitlist_offer": (
        f"{{{{company}}}}: {_DETAILS} is free. Answer before {{{{offer_deadline}}}}."
    ),
    "waitlist_offer_taken": (
        f"{{{{company}}}}: {_DETAILS} has been taken by someone else. You stay on the waitlist."
    ),
    "waitlist_expired": (
        "{{company}}: your waitlist request for {{service}} ended on {{waitlist_until}} "
        "({{time_zone}}). You are welcome to book again."
    ),
    "verification_code": (
        "{{company}}: your verification code is {{code}}. It is valid for {{code_minutes}} minutes."
    ),
    "staff_alert": "{{company}} {{alert_kind}}: {{summary}} {{client_contact}}",
    "daily_agenda": "{{company}} agenda for tomorrow:\n{{agenda}}",
    "past_cutoff": (
        "{{company}}: it is too late to change {{reference_code}} online; "
        "the company has been told and will contact you."
    ),
    "reschedule_requested": (
        "{{company}}: choose a new time for {{reference_code}}: {{reschedule_link}}"
    ),
    "which_appointment": (
        "{{company}}: you have several appointments: {{appointments}}. Reply 1 (confirm), "
        "2 (cancel) or 3 (reschedule) followed by the reference code."
    ),
}
_SMS_OPTIONS = " Reply 1 to confirm, 2 to cancel, 3 to reschedule."
_OFFER_OPTIONS = " Reply 1 to accept, 2 to decline."
_EMAIL_OPTIONS = " Cancel: {{cancel_link}} Reschedule: {{reschedule_link}}"


def default_template(key: str, channel: str) -> Template:
    body = _BODIES[key]
    if key == "reminder":
        body += _EMAIL_OPTIONS if channel == "email" else _SMS_OPTIONS
    if key == "waitlist_offer" and channel != "email":
        body += _OFFER_OPTIONS
    subject = _SUBJECTS[key] if channel == "email" else None
    return Template(subject, body)
