"""Full schema of SPEC section 11: enums, tables, checks, exclusions, triggers, expire_holds.

Every tenant table carries `company_id`; references between tenant tables use composite
foreign keys `(company_id, x_id) -> x(company_id, id)` so a row can never point into
another company, even for roles that bypass row-level security.

Revision ID: 0003
Revises: 0002
Create Date: 2025-11-25
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUMS: dict[str, tuple[str, ...]] = {
    "company_status": ("active", "suspended"),
    "company_user_status": ("invited", "active", "disabled"),
    "security_actor_type": ("platform_admin", "company_user", "api_key", "system"),
    "security_outcome": ("success", "failure"),
    "api_key_kind": ("secret", "publishable"),
    "webhook_delivery_status": ("pending", "delivered", "retrying", "dead"),
    "model_provider": ("anthropic", "bedrock", "vertex", "openai_compatible", "ollama"),
    "slot_type": ("interval", "night_range"),
    "fee_kind": ("price", "deposit", "no_show_fee"),
    "resource_kind": ("person", "asset"),
    "schedule_exception_kind": ("closed", "extra_open"),
    "channel": ("whatsapp", "sms", "email", "chat", "api"),
    "location_mode": ("fixed", "per_schedule_block"),
    "deadline_policy": ("auto_cancel", "keep_unconfirmed"),
    "appointment_status": (
        "held",
        "booked",
        "confirmed",
        "expired",
        "cancelled",
        "completed",
        "no_show",
    ),
    "hold_purpose": ("client", "waitlist_offer"),
    "cancel_reason": ("client_request", "staff_request", "auto_deadline", "rescheduled"),
    "payment_status": ("unpaid", "partly_paid", "paid", "refunded"),
    "event_actor_type": ("client", "company_user", "api_key", "system"),
    "staff_actor_type": ("company_user", "api_key"),
    "reminder_status": ("pending", "sent", "skipped", "cancelled", "failed"),
    "waitlist_entry_status": ("waiting", "offered", "fulfilled", "withdrawn", "expired"),
    "waitlist_offer_status": ("open", "accepted", "declined", "expired", "taken"),
    "session_status": ("open", "closed", "handed_off", "expired"),
    "message_role": ("client", "assistant", "staff", "system"),
    "notification_status": ("queued", "sent", "delivered", "failed", "skipped"),
    "inbox_item_kind": ("handoff", "unconfirmed", "unclear_reply", "past_cutoff", "not_understood"),
    "inbox_item_status": ("open", "closed"),
}

E164 = r"'^\+[1-9][0-9]{1,14}$'"
ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid()"
TENANT = "company_id uuid NOT NULL REFERENCES companies (id)"
CREATED = "created_at timestamptz NOT NULL DEFAULT now()"
UPDATED = "updated_at timestamptz NOT NULL DEFAULT now()"
TENANT_KEY = "UNIQUE (company_id, id)"
FEE_CHECK = (
    "CHECK ((fee_amount IS NULL) = (fee_currency IS NULL) "
    "AND (fee_amount IS NULL) = (fee_kind IS NULL)), "
    "CHECK (fee_amount >= 0), CHECK (fee_currency ~ '^[A-Z]{3}$')"
)


def ref(column: str, table: str) -> str:
    return f"FOREIGN KEY (company_id, {column}) REFERENCES {table} (company_id, id)"


NO_SHOW_DEFAULT = """'{"counts_late_cancellation": false, "window_months": 12,
  "actions": [{"count": 1, "action": "warn"},
              {"count": 2, "action": "limit_active", "limit": 1},
              {"count": 4, "action": "block"}],
  "prepaid_exempt": true}'::jsonb"""
WAITLIST_DEFAULT = """'{"offer_mode": "batch", "batch_size": 5, "priority": "longest_waiting",
  "offer_window_near_minutes": 30, "offer_window_far_minutes": 240,
  "near_threshold_hours": 24, "max_offers_per_entry_per_day": 1,
  "waitlist_first": true}'::jsonb"""
RETENTION_DEFAULT = """'{"messages_days": 90, "appointments_months": 24, "waitlist_days": 30,
  "notifications_days": 90, "audit_months": 24, "security_events_months": 24,
  "inactive_clients_months": 24}'::jsonb"""

# Nullable policy overrides shared by services (SPEC 7, fields marked "(service)").
SERVICE_OVERRIDES = """
  hold_minutes int CHECK (hold_minutes > 0),
  min_lead_minutes int CHECK (min_lead_minutes >= 0),
  max_horizon_days int CHECK (max_horizon_days > 0),
  reminder_offsets_minutes int[],
  confirmation_deadline_minutes int CHECK (confirmation_deadline_minutes >= 0),
  deadline_policy deadline_policy,
  cancellation_cutoff_minutes int CHECK (cancellation_cutoff_minutes >= 0),
  max_active_per_client_service int CHECK (max_active_per_client_service > 0),
  no_show_policy jsonb,
  waitlist_policy jsonb
"""

TABLES: list[str] = [
    f"""
    CREATE TABLE companies (
      {ID},
      name text NOT NULL,
      slug citext NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9]([a-z0-9-]{{0,62}}[a-z0-9])?$'),
      time_zone text NOT NULL DEFAULT 'Europe/Bucharest',
      default_language text NOT NULL,
      supported_languages text[] NOT NULL DEFAULT '{{}}',
      pivot_languages text[] NOT NULL DEFAULT '{{}}',
      hold_minutes int NOT NULL DEFAULT 5 CHECK (hold_minutes > 0),
      min_lead_minutes int NOT NULL DEFAULT 120 CHECK (min_lead_minutes >= 0),
      max_horizon_days int NOT NULL DEFAULT 60 CHECK (max_horizon_days > 0),
      slots_shown int NOT NULL DEFAULT 6 CHECK (slots_shown > 0),
      reminder_offsets_minutes int[] NOT NULL DEFAULT '{{1440,120}}',
      quiet_hours_start time NOT NULL DEFAULT '21:00',
      quiet_hours_end time NOT NULL DEFAULT '08:00',
      confirmation_deadline_minutes int NOT NULL DEFAULT 120
        CHECK (confirmation_deadline_minutes >= 0),
      deadline_policy deadline_policy NOT NULL DEFAULT 'keep_unconfirmed',
      cancellation_cutoff_minutes int NOT NULL DEFAULT 120
        CHECK (cancellation_cutoff_minutes >= 0),
      max_active_per_client_service int NOT NULL DEFAULT 2
        CHECK (max_active_per_client_service > 0),
      max_waitlist_per_client int NOT NULL DEFAULT 3 CHECK (max_waitlist_per_client >= 0),
      notification_fallback channel[] NOT NULL DEFAULT '{{whatsapp,sms,email}}',
      session_idle_minutes int NOT NULL DEFAULT 15 CHECK (session_idle_minutes > 0),
      max_turns_per_session int NOT NULL DEFAULT 30 CHECK (max_turns_per_session > 0),
      location_mode location_mode NOT NULL DEFAULT 'fixed',
      no_show_policy jsonb NOT NULL DEFAULT {NO_SHOW_DEFAULT},
      waitlist_policy jsonb NOT NULL DEFAULT {WAITLIST_DEFAULT},
      retention_policy jsonb NOT NULL DEFAULT {RETENTION_DEFAULT},
      inbox_email citext,
      staff_whatsapp_e164 text CHECK (staff_whatsapp_e164 ~ {E164}),
      status company_status NOT NULL DEFAULT 'active',
      suspended_at timestamptz,
      suspended_reason text,
      idp_organization_id text UNIQUE,
      {CREATED},
      {UPDATED},
      CHECK ((status = 'suspended') = (suspended_at IS NOT NULL))
    )
    """,
    f"""
    CREATE TABLE company_users (
      {ID},
      {TENANT},
      idp_subject text UNIQUE,
      email citext NOT NULL,
      display_name text,
      roles text[] NOT NULL
        CHECK (cardinality(roles) > 0 AND roles <@ ARRAY['company_admin', 'staff']),
      status company_user_status NOT NULL DEFAULT 'invited',
      invited_at timestamptz,
      last_seen_at timestamptz,
      {CREATED},
      {UPDATED},
      {TENANT_KEY},
      UNIQUE (company_id, email)
    )
    """,
    f"""
    CREATE TABLE security_events (
      {ID},
      company_id uuid REFERENCES companies (id),
      actor_type security_actor_type NOT NULL,
      actor_id text,
      event_type text NOT NULL,
      outcome security_outcome NOT NULL,
      source_ip inet,
      detail jsonb NOT NULL DEFAULT '{{}}',
      {CREATED}
    )
    """,
    f"""
    CREATE TABLE api_keys (
      {ID},
      {TENANT},
      name text NOT NULL,
      kind api_key_kind NOT NULL,
      key_id text NOT NULL UNIQUE CHECK (key_id ~ '^[0-9A-Za-z]{{12}}$'),
      key_hash bytea NOT NULL UNIQUE CHECK (octet_length(key_hash) = 32),
      scopes text[] NOT NULL CHECK (
        cardinality(scopes) > 0
        AND scopes <@ ARRAY['admin', 'staff', 'booking', 'conversation']
      ),
      allowed_origins text[] NOT NULL DEFAULT '{{}}',
      expires_at timestamptz NOT NULL,
      revoked_at timestamptz,
      last_used_at timestamptz,
      created_by uuid NOT NULL,
      rotated_from_id uuid,
      {CREATED},
      {TENANT_KEY},
      {ref("created_by", "company_users")},
      {ref("rotated_from_id", "api_keys")},
      CHECK (kind = 'secret' OR scopes <@ ARRAY['conversation'])
    )
    """,
    f"""
    CREATE TABLE webhook_endpoints (
      {ID},
      {TENANT},
      url text NOT NULL CHECK (url ~ '^https://'),
      secret_ciphertext bytea NOT NULL,
      event_types text[] NOT NULL CHECK (cardinality(event_types) > 0),
      active boolean NOT NULL DEFAULT true,
      {CREATED},
      {UPDATED},
      {TENANT_KEY}
    )
    """,
    f"""
    CREATE TABLE webhook_deliveries (
      {ID},
      {TENANT},
      endpoint_id uuid NOT NULL,
      event_id uuid NOT NULL,
      event_type text NOT NULL,
      payload jsonb NOT NULL,
      status webhook_delivery_status NOT NULL DEFAULT 'pending',
      attempts int NOT NULL DEFAULT 0 CHECK (attempts >= 0),
      next_attempt_at timestamptz,
      last_error text,
      delivered_at timestamptz,
      {CREATED},
      {UPDATED},
      {ref("endpoint_id", "webhook_endpoints")},
      UNIQUE (endpoint_id, event_id)
    )
    """,
    f"""
    CREATE TABLE model_registry (
      {ID},
      company_id uuid REFERENCES companies (id),
      node text NOT NULL,
      provider model_provider NOT NULL,
      model text NOT NULL,
      base_url text,
      temperature numeric(3,2) CHECK (temperature BETWEEN 0 AND 2),
      max_tokens int CHECK (max_tokens > 0),
      timeout_ms int CHECK (timeout_ms > 0),
      fallback_model text,
      escalation_model text,
      {CREATED},
      {UPDATED},
      UNIQUE NULLS NOT DISTINCT (company_id, node)
    )
    """,
    f"""
    CREATE TABLE service_categories (
      {ID},
      {TENANT},
      name text NOT NULL,
      sort_order int NOT NULL DEFAULT 0,
      {CREATED},
      {UPDATED},
      {TENANT_KEY}
    )
    """,
    f"""
    CREATE TABLE services (
      {ID},
      {TENANT},
      category_id uuid,
      name text NOT NULL,
      slot_type slot_type NOT NULL,
      duration_minutes int CHECK (duration_minutes > 0),
      buffer_minutes int NOT NULL DEFAULT 0 CHECK (buffer_minutes >= 0),
      check_in_time time,
      check_out_time time,
      fee_amount numeric(12,2),
      fee_currency char(3),
      fee_kind fee_kind,
      required_fields jsonb NOT NULL DEFAULT '[]',
      sensitive boolean NOT NULL DEFAULT false,
      active boolean NOT NULL DEFAULT true,
      {SERVICE_OVERRIDES},
      {CREATED},
      {UPDATED},
      {TENANT_KEY},
      {ref("category_id", "service_categories")},
      CHECK (slot_type <> 'interval' OR duration_minutes IS NOT NULL),
      CHECK (slot_type <> 'night_range'
             OR (check_in_time IS NOT NULL AND check_out_time IS NOT NULL)),
      {FEE_CHECK}
    )
    """,
    f"""
    CREATE TABLE locations (
      {ID},
      {TENANT},
      name text NOT NULL,
      address text,
      {CREATED},
      {UPDATED},
      {TENANT_KEY}
    )
    """,
    f"""
    CREATE TABLE resources (
      {ID},
      {TENANT},
      kind resource_kind NOT NULL,
      name text NOT NULL,
      capacity int NOT NULL DEFAULT 1 CHECK (capacity >= 1),
      seats int CHECK (seats >= 1),
      room_type text,
      default_location_id uuid,
      active boolean NOT NULL DEFAULT true,
      {CREATED},
      {UPDATED},
      {TENANT_KEY},
      {ref("default_location_id", "locations")}
    )
    """,
    f"""
    CREATE TABLE service_resources (
      {TENANT},
      service_id uuid NOT NULL,
      resource_id uuid NOT NULL,
      PRIMARY KEY (service_id, resource_id),
      {ref("service_id", "services")} ON DELETE CASCADE,
      {ref("resource_id", "resources")} ON DELETE CASCADE
    )
    """,
    f"""
    CREATE TABLE schedule_blocks (
      {ID},
      {TENANT},
      resource_id uuid NOT NULL,
      weekday smallint NOT NULL CHECK (weekday BETWEEN 1 AND 7),
      minutes int4range NOT NULL
        CHECK (NOT isempty(minutes) AND lower(minutes) >= 0 AND upper(minutes) <= 1440),
      valid daterange NOT NULL CHECK (NOT isempty(valid)),
      location_id uuid,
      {CREATED},
      {ref("resource_id", "resources")} ON DELETE CASCADE,
      {ref("location_id", "locations")},
      CONSTRAINT schedule_blocks_no_overlap EXCLUDE USING gist (
        resource_id WITH =, weekday WITH =, minutes WITH &&, valid WITH &&),
      CONSTRAINT schedule_blocks_location_conflict EXCLUDE USING gist (
        location_id WITH =, weekday WITH =, minutes WITH &&, valid WITH &&)
        WHERE (location_id IS NOT NULL)
    )
    """,
    f"""
    CREATE TABLE schedule_exceptions (
      {ID},
      {TENANT},
      resource_id uuid,
      kind schedule_exception_kind NOT NULL,
      period tstzrange NOT NULL CHECK (NOT isempty(period)),
      reason text,
      {CREATED},
      {ref("resource_id", "resources")} ON DELETE CASCADE
    )
    """,
    f"""
    CREATE TABLE stay_rules (
      {ID},
      {TENANT},
      room_type text NOT NULL,
      dates daterange NOT NULL CHECK (NOT isempty(dates)),
      min_nights int CHECK (min_nights >= 1),
      max_nights int CHECK (max_nights >= 1),
      closed_to_arrival boolean NOT NULL DEFAULT false,
      closed_to_departure boolean NOT NULL DEFAULT false,
      min_advance_days int CHECK (min_advance_days >= 0),
      max_advance_days int CHECK (max_advance_days >= 0),
      {CREATED},
      CHECK (min_nights <= max_nights),
      CHECK (min_advance_days <= max_advance_days),
      CONSTRAINT stay_rules_no_overlap EXCLUDE USING gist (
        company_id WITH =, room_type WITH =, dates WITH &&)
    )
    """,
    f"""
    CREATE TABLE clients (
      {ID},
      {TENANT},
      phone_e164 text CHECK (phone_e164 ~ {E164}),
      email citext CHECK (email ~ '^[^@[:space:]]+@[^@[:space:]]+$'),
      name text,
      language text,
      preferred_channel channel,
      restriction jsonb,
      restricted_until timestamptz,
      last_activity_at timestamptz,
      {CREATED},
      {UPDATED},
      {TENANT_KEY},
      UNIQUE (company_id, phone_e164),
      UNIQUE (company_id, email),
      CONSTRAINT clients_phone_or_email CHECK (phone_e164 IS NOT NULL OR email IS NOT NULL)
    )
    """,
    f"""
    CREATE TABLE client_consents (
      {ID},
      {TENANT},
      client_id uuid NOT NULL,
      channel channel NOT NULL,
      granted boolean NOT NULL,
      source text NOT NULL,
      recorded_at timestamptz NOT NULL,
      {ref("client_id", "clients")} ON DELETE CASCADE
    )
    """,
    f"""
    CREATE TABLE client_verifications (
      {ID},
      {TENANT},
      client_id uuid NOT NULL,
      channel channel NOT NULL,
      code_hash bytea NOT NULL,
      attempts int NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
      expires_at timestamptz NOT NULL,
      verified_at timestamptz,
      {CREATED},
      {ref("client_id", "clients")} ON DELETE CASCADE
    )
    """,
    f"""
    CREATE TABLE sessions (
      {ID},
      {TENANT},
      client_id uuid,
      channel channel NOT NULL,
      language text,
      status session_status NOT NULL DEFAULT 'open',
      graph_thread_id text NOT NULL UNIQUE,
      turns int NOT NULL DEFAULT 0 CHECK (turns >= 0),
      started_at timestamptz NOT NULL DEFAULT now(),
      last_activity_at timestamptz NOT NULL DEFAULT now(),
      ended_at timestamptz,
      {TENANT_KEY},
      {ref("client_id", "clients")}
    )
    """,
    f"""
    CREATE TABLE messages (
      {ID},
      {TENANT},
      session_id uuid NOT NULL,
      role message_role NOT NULL,
      content text NOT NULL,
      external_id text,
      {CREATED},
      {ref("session_id", "sessions")} ON DELETE CASCADE
    )
    """,
    f"""
    CREATE TABLE appointments (
      {ID},
      {TENANT},
      reference_code text NOT NULL CHECK (reference_code ~ '^APT-[2-9A-HJ-NP-Z]{{6}}$'),
      client_id uuid,
      service_id uuid NOT NULL,
      resource_id uuid NOT NULL,
      period tstzrange NOT NULL
        CHECK (NOT isempty(period) AND NOT lower_inf(period) AND NOT upper_inf(period)),
      party_size int CHECK (party_size >= 1),
      status appointment_status NOT NULL,
      hold_purpose hold_purpose,
      hold_expires_at timestamptz,
      exclusive boolean NOT NULL DEFAULT false,
      booking_data jsonb NOT NULL DEFAULT '{{}}',
      fee_amount numeric(12,2),
      fee_currency char(3),
      fee_kind fee_kind,
      payment_status payment_status NOT NULL DEFAULT 'unpaid',
      paid_amount numeric(12,2) CHECK (paid_amount >= 0),
      booked_at timestamptz,
      confirmed_at timestamptz,
      cancelled_at timestamptz,
      cancel_reason cancel_reason,
      outcome_marked_at timestamptz,
      outcome_marked_by_type staff_actor_type,
      outcome_marked_by_id text,
      rescheduled_from_id uuid,
      created_via channel NOT NULL,
      session_id uuid,
      version int NOT NULL DEFAULT 1 CHECK (version >= 1),
      {CREATED},
      {UPDATED},
      {TENANT_KEY},
      CONSTRAINT appointments_reference_code_unique UNIQUE (company_id, reference_code),
      {ref("client_id", "clients")},
      {ref("service_id", "services")},
      {ref("resource_id", "resources")},
      {ref("rescheduled_from_id", "appointments")},
      {ref("session_id", "sessions")},
      CONSTRAINT appointments_hold_fields CHECK (
        status <> 'held' OR (hold_expires_at IS NOT NULL AND hold_purpose IS NOT NULL)),
      CONSTRAINT appointments_client_required CHECK (
        client_id IS NOT NULL
        OR (hold_purpose = 'waitlist_offer' AND status IN ('held', 'expired'))),
      CONSTRAINT appointments_cancel_reason CHECK (
        status <> 'cancelled' OR cancel_reason IS NOT NULL),
      {FEE_CHECK},
      CONSTRAINT appointments_no_overlap EXCLUDE USING gist (
        resource_id WITH =, period WITH &&)
        WHERE (exclusive AND status IN ('held', 'booked', 'confirmed'))
    )
    """,
    f"""
    CREATE TABLE appointment_events (
      {ID},
      {TENANT},
      appointment_id uuid NOT NULL,
      from_status appointment_status,
      to_status appointment_status NOT NULL,
      actor_type event_actor_type NOT NULL,
      actor_id text,
      channel channel,
      detail jsonb NOT NULL DEFAULT '{{}}',
      {CREATED},
      {ref("appointment_id", "appointments")} ON DELETE CASCADE
    )
    """,
    f"""
    CREATE TABLE reminders (
      {ID},
      {TENANT},
      appointment_id uuid NOT NULL,
      offset_minutes int NOT NULL CHECK (offset_minutes > 0),
      send_at timestamptz NOT NULL,
      status reminder_status NOT NULL DEFAULT 'pending',
      sent_at timestamptz,
      {CREATED},
      {ref("appointment_id", "appointments")} ON DELETE CASCADE,
      UNIQUE (appointment_id, offset_minutes)
    )
    """,
    f"""
    CREATE TABLE waitlist_entries (
      {ID},
      {TENANT},
      client_id uuid NOT NULL,
      service_id uuid NOT NULL,
      resource_id uuid,
      wanted tstzrange NOT NULL CHECK (NOT isempty(wanted)),
      preferred_times jsonb NOT NULL DEFAULT '[]',
      party_size int CHECK (party_size >= 1),
      booking_data jsonb NOT NULL DEFAULT '{{}}',
      status waitlist_entry_status NOT NULL DEFAULT 'waiting',
      joined_at timestamptz NOT NULL DEFAULT now(),
      expires_at timestamptz NOT NULL,
      fulfilled_appointment_id uuid,
      {TENANT_KEY},
      {ref("client_id", "clients")} ON DELETE CASCADE,
      {ref("service_id", "services")},
      {ref("resource_id", "resources")},
      {ref("fulfilled_appointment_id", "appointments")},
      CHECK (status <> 'fulfilled' OR fulfilled_appointment_id IS NOT NULL)
    )
    """,
    f"""
    CREATE TABLE waitlist_offers (
      {ID},
      {TENANT},
      entry_id uuid NOT NULL,
      hold_id uuid NOT NULL,
      status waitlist_offer_status NOT NULL DEFAULT 'open',
      offered_at timestamptz NOT NULL,
      expires_at timestamptz NOT NULL,
      responded_at timestamptz,
      {TENANT_KEY},
      {ref("entry_id", "waitlist_entries")} ON DELETE CASCADE,
      {ref("hold_id", "appointments")}
    )
    """,
    f"""
    CREATE TABLE faq_entries (
      {ID},
      {TENANT},
      question text NOT NULL,
      answer text NOT NULL,
      language text NOT NULL,
      {CREATED},
      {UPDATED}
    )
    """,
    f"""
    CREATE TABLE message_templates (
      {ID},
      {TENANT},
      key text NOT NULL,
      channel channel NOT NULL,
      language text NOT NULL,
      subject text,
      body text NOT NULL,
      whatsapp_template_name text,
      approved boolean NOT NULL DEFAULT false,
      {CREATED},
      {UPDATED},
      UNIQUE (company_id, key, channel, language)
    )
    """,
    f"""
    CREATE TABLE notifications (
      {ID},
      {TENANT},
      client_id uuid,
      appointment_id uuid,
      waitlist_offer_id uuid,
      template_key text NOT NULL,
      channel channel NOT NULL,
      language text,
      recipient text NOT NULL,
      status notification_status NOT NULL DEFAULT 'queued',
      provider_message_id text UNIQUE,
      error text,
      sent_at timestamptz,
      {CREATED},
      {UPDATED},
      {ref("client_id", "clients")} ON DELETE CASCADE,
      {ref("appointment_id", "appointments")},
      {ref("waitlist_offer_id", "waitlist_offers")}
    )
    """,
    f"""
    CREATE TABLE inbox_items (
      {ID},
      {TENANT},
      kind inbox_item_kind NOT NULL,
      status inbox_item_status NOT NULL DEFAULT 'open',
      client_id uuid,
      appointment_id uuid,
      session_id uuid,
      summary text NOT NULL,
      closed_at timestamptz,
      closed_by_type staff_actor_type,
      closed_by_id text,
      close_note text,
      {CREATED},
      {ref("client_id", "clients")},
      {ref("appointment_id", "appointments")},
      {ref("session_id", "sessions")},
      CHECK ((status = 'closed') = (closed_at IS NOT NULL))
    )
    """,
]

INDEXES = [
    "CREATE INDEX appointments_resource_period ON appointments USING gist (resource_id, period)",
    "CREATE INDEX appointments_held_expiry ON appointments (hold_expires_at) "
    "WHERE status = 'held'",
    "CREATE INDEX appointments_client ON appointments (company_id, client_id)",
    "CREATE INDEX appointment_events_appointment ON appointment_events (appointment_id, created_at)",
    "CREATE INDEX reminders_due ON reminders (send_at) WHERE status = 'pending'",
    "CREATE INDEX webhook_deliveries_due ON webhook_deliveries (next_attempt_at) "
    "WHERE status IN ('pending', 'retrying')",
    "CREATE INDEX waitlist_entries_service ON waitlist_entries (company_id, service_id, status)",
    "CREATE INDEX waitlist_offers_open ON waitlist_offers (expires_at) WHERE status = 'open'",
    "CREATE INDEX security_events_company ON security_events (company_id, created_at)",
    "CREATE INDEX messages_session ON messages (session_id, created_at)",
    "CREATE INDEX inbox_items_open ON inbox_items (company_id, status, created_at)",
    "CREATE INDEX client_consents_client ON client_consents (client_id, channel, recorded_at)",
]

FUNCTIONS = [
    # Capacity-N enforcement (SPEC 11.3): lock the resource row so concurrent writers on
    # one resource serialise, set `exclusive`, and count overlapping active appointments.
    """
    CREATE FUNCTION appointments_enforce_capacity() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
      resource_capacity int;
      overlapping int;
    BEGIN
      SELECT capacity INTO resource_capacity
        FROM resources WHERE id = NEW.resource_id FOR UPDATE;
      IF resource_capacity IS NULL THEN
        RETURN NEW;  -- unknown or invisible resource: the foreign key rejects the row
      END IF;
      NEW.exclusive := (resource_capacity = 1);
      IF resource_capacity > 1 AND NEW.status IN ('held', 'booked', 'confirmed') THEN
        SELECT count(*) INTO overlapping
          FROM appointments
         WHERE resource_id = NEW.resource_id
           AND id <> NEW.id
           AND status IN ('held', 'booked', 'confirmed')
           AND period && NEW.period;
        IF overlapping >= resource_capacity THEN
          RAISE EXCEPTION 'resource % is at capacity for %', NEW.resource_id, NEW.period
            USING ERRCODE = 'exclusion_violation', CONSTRAINT = 'appointments_capacity';
        END IF;
      END IF;
      RETURN NEW;
    END
    $$
    """,
    """
    CREATE TRIGGER appointments_capacity
      BEFORE INSERT OR UPDATE OF resource_id, period, status ON appointments
      FOR EACH ROW EXECUTE FUNCTION appointments_enforce_capacity()
    """,
    # Audit trail (SPEC 11.3). SECURITY DEFINER so API roles need no INSERT privilege on
    # appointment_events and cannot forge audit rows.
    """
    CREATE FUNCTION appointments_write_event() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
    BEGIN
      IF TG_OP = 'UPDATE' AND NEW.status IS NOT DISTINCT FROM OLD.status THEN
        RETURN NULL;
      END IF;
      INSERT INTO appointment_events
        (company_id, appointment_id, from_status, to_status, actor_type, actor_id, channel,
         created_at)
      VALUES (
        NEW.company_id,
        NEW.id,
        CASE WHEN TG_OP = 'UPDATE' THEN OLD.status END,
        NEW.status,
        COALESCE(NULLIF(current_setting('app.actor_type', true), ''), 'system')::event_actor_type,
        NULLIF(current_setting('app.actor_id', true), ''),
        NULLIF(current_setting('app.channel', true), '')::channel,
        clock_timestamp()
      );
      RETURN NULL;
    END
    $$
    """,
    """
    CREATE TRIGGER appointments_audit
      AFTER INSERT OR UPDATE OF status ON appointments
      FOR EACH ROW EXECUTE FUNCTION appointments_write_event()
    """,
    # Release expired holds (BR-04). NULL resource: every hold visible to the caller.
    """
    CREATE FUNCTION expire_holds(p_resource_id uuid, p_now timestamptz DEFAULT now())
    RETURNS integer LANGUAGE plpgsql AS $$
    DECLARE
      released integer;
    BEGIN
      UPDATE appointments
         SET status = 'expired'
       WHERE status = 'held'
         AND hold_expires_at <= p_now
         AND (p_resource_id IS NULL OR resource_id = p_resource_id);
      GET DIAGNOSTICS released = ROW_COUNT;
      RETURN released;
    END
    $$
    """,
]


def upgrade() -> None:
    for name, values in ENUMS.items():
        labels = ", ".join(f"'{v}'" for v in values)
        op.execute(f"CREATE TYPE {name} AS ENUM ({labels})")
    for ddl in TABLES:
        op.execute(ddl)
    for ddl in INDEXES:
        op.execute(ddl)
    for ddl in FUNCTIONS:
        op.execute(ddl)


def downgrade() -> None:
    op.execute("DROP FUNCTION expire_holds(uuid, timestamptz)")
    for ddl in reversed(TABLES):
        table = ddl.split("CREATE TABLE ", 1)[1].split(" ", 1)[0]
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION appointments_write_event()")
    op.execute("DROP FUNCTION appointments_enforce_capacity()")
    for name in reversed(ENUMS):
        op.execute(f"DROP TYPE {name}")
