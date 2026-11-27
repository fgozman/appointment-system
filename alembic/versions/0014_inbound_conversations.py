"""Inbound conversations (Phase 8, SPEC 10.2 Inbound): three more SECURITY DEFINER lookups
(EXECUTE for `app_api` only) that find, for a phone and before any tenant context, its open
WhatsApp/SMS session, its open waitlist offers, and the company where it is a known client
with the latest activity. Suspended companies are never returned.

Revision ID: 0014
Revises: 0013
Create Date: 2026-03-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SAFE = "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp"
FUNCTIONS = {
    "inbound_open_session(text, channel)": f"""
        CREATE FUNCTION inbound_open_session(p_phone text, p_channel channel)
        RETURNS TABLE (company_id uuid, session_id uuid, client_id uuid)
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT s.company_id, s.id, s.client_id
            FROM sessions s
            JOIN clients c ON c.company_id = s.company_id AND c.id = s.client_id
            JOIN companies co ON co.id = s.company_id
           WHERE c.phone_e164 = p_phone AND s.channel = p_channel AND s.status = 'open'
             AND co.status = 'active'
           ORDER BY s.last_activity_at DESC, s.id
           LIMIT 1
        $$
    """,
    "inbound_open_offers(text)": f"""
        CREATE FUNCTION inbound_open_offers(p_phone text)
        RETURNS TABLE (company_id uuid, offer_id uuid, client_id uuid, offered_at timestamptz)
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT o.company_id, o.id, e.client_id, o.offered_at
            FROM waitlist_offers o
            JOIN waitlist_entries e ON e.company_id = o.company_id AND e.id = o.entry_id
            JOIN clients c ON c.company_id = e.company_id AND c.id = e.client_id
            JOIN companies co ON co.id = o.company_id
           WHERE c.phone_e164 = p_phone AND o.status = 'open' AND co.status = 'active'
           ORDER BY o.offered_at DESC, o.id
        $$
    """,
    "inbound_client_company(text)": f"""
        CREATE FUNCTION inbound_client_company(p_phone text)
        RETURNS TABLE (company_id uuid, client_id uuid)
        LANGUAGE sql STABLE {SAFE} AS $$
          SELECT c.company_id, c.id
            FROM clients c
            JOIN companies co ON co.id = c.company_id
           WHERE c.phone_e164 = p_phone AND co.status = 'active'
           ORDER BY coalesce(c.last_activity_at, c.created_at) DESC, c.id
           LIMIT 1
        $$
    """,
}


def upgrade() -> None:
    for signature, body in FUNCTIONS.items():
        op.execute(body)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO app_api")


def downgrade() -> None:
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
