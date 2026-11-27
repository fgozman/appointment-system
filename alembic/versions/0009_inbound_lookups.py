"""Inbound callbacks (SPEC 10.2 Inbound) arrive without a principal, so the company is found
through two SECURITY DEFINER functions (EXECUTE for `app_api` only), like the auth lookups
of 0005: `inbound_reply_threads(phone, since)` lists the reminder threads of a phone
(appointments still `booked`/`confirmed` starting after `since` whose reminder was sent to
that phone by WhatsApp or SMS); `inbound_notification_company(provider_message_id)` maps a
delivery status to its company. `notifications.unclear_replies` counts unclear replies per
reminder thread (Flow B 7).

Revision ID: 0009
Revises: 0008
Create Date: 2026-03-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SAFE = "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp"
FUNCTIONS = {
    "inbound_reply_threads(text, timestamptz)": f"""
        CREATE FUNCTION inbound_reply_threads(p_phone text, p_since timestamptz)
        RETURNS TABLE (
          company_id uuid, appointment_id uuid, client_id uuid, reference_code text,
          starts_at timestamptz, notification_id uuid, reminded_at timestamptz
        )
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT DISTINCT ON (a.id) a.company_id, a.id, a.client_id, a.reference_code,
                 lower(a.period),
                 n.id, n.created_at
            FROM notifications n
            JOIN appointments a ON a.company_id = n.company_id AND a.id = n.appointment_id
           WHERE n.template_key = 'reminder' AND n.recipient = p_phone
             AND n.channel IN ('whatsapp', 'sms') AND n.status IN ('sent', 'delivered')
             AND a.status IN ('booked', 'confirmed') AND lower(a.period) > p_since
           ORDER BY a.id, n.created_at DESC
        $$
    """,
    "inbound_notification_company(text)": f"""
        CREATE FUNCTION inbound_notification_company(p_provider_message_id text)
        RETURNS uuid
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT n.company_id FROM notifications n
           WHERE n.provider_message_id = p_provider_message_id
        $$
    """,
}


def upgrade() -> None:
    op.execute(
        "ALTER TABLE notifications ADD COLUMN unclear_replies integer NOT NULL DEFAULT 0"
    )
    op.execute(
        "CREATE INDEX notifications_reminder_recipient ON notifications (recipient, created_at) "
        "WHERE template_key = 'reminder'"
    )
    for signature, body in FUNCTIONS.items():
        op.execute(body)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO app_api")


def downgrade() -> None:
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("DROP INDEX notifications_reminder_recipient")
    op.execute("ALTER TABLE notifications DROP COLUMN unclear_replies")
