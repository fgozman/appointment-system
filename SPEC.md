# Appointment System — Implementation Specification v1

> **For the coding agent.** This file is the single source of truth. Build the system phase by phase
> (section 15), test-first (rules in `AGENTS.md`). Do not start a phase until every test of the previous phase passes.
> If this spec is ambiguous or contradicts itself, stop and ask; do not guess. If you change behaviour,
> update this file in the same commit.
>
> **Usage with pi:** keep this file at the repository root as `SPEC.md`, then run, for example,
> `pi @SPEC.md "Implement Phase 3"`. `AGENTS.md` at the repository root carries the working
> rules (TDD, definition of done), so pi loads them in every session. `DEPLOYMENT.md` specifies environments,
> infrastructure, CI/CD, backups and operations, with its own verification tests (`T-D-xx`).

---

## Contents

1. Agent working rules (see AGENTS.md)
2. Product summary and scope
3. Glossary
4. Technology stack and repository layout
5. Domain model and state machines
6. Business rules (BR-01 … BR-24)
7. Configurable policies and defaults
8. Flows A–E
9. Notifications
10. Web API
11. Database design
12. Conversation graph and model layer
13. Non-functional requirements
14. Data retention and privacy
15. Implementation phases (TDD plan)
16. Traceability: rules → phases
17. Out of scope for v1

---

## 1. Agent working rules (TDD)

The working rules live in **`AGENTS.md`** at the repository root, which pi loads in every session: the TDD loop, test rules, definition of done, architecture rules and safety rules. They are not repeated here, so there is one place to change them.

This specification defines **what** to build; `AGENTS.md` defines **how** to work.

---

## 2. Product summary and scope

A multi-tenant appointment platform. A **client** books a time slot for a company's **service** through a conversation (WhatsApp or any channel built on the API) or through structured API calls. The system sends reminders asking the client to confirm, handles cancellations, reschedules and a waitlist, and keeps staff informed through an inbox. Each **company** configures its services, resources, schedules and policies through the API.

Supported domains (all configured, not coded separately):

| Domain | Services | Resource booked | Slot shape | Extra booking data |
| --- | --- | --- | --- | --- |
| Restaurant | Table reservation | Table, by seats | Fixed sitting, e.g. 2 h | Party size, requests |
| Hotel | Room reservation | Room, by room type | Night range with check-in/out times | Stay dates, guests |
| Health clinic | ORL, urology, cardiology consultation | Doctor, with their cabinet as one resource | Fixed duration, e.g. 20–30 min | Patient name, date of birth |
| Public institution | Land registry (carte funciară) request, tax payment | Desk or clerk | Short fixed duration; parallel desks | Personal ID number, request type |

**In scope (v1):** the Web API only (Platform, Admin, Staff, Booking, Conversation, Inbound callbacks, outgoing webhooks) and the back end behind it: platform super admins who onboard companies, company user accounts signing in with OAuth 2.0 / OpenID Connect (JWT access tokens), API keys that company admins create for their API clients, booking conversation driven by a language model, WhatsApp booking channel, reminders and confirmation, cancel and reschedule, waitlist, fee display, no-show tracking, notifications, staff inbox, multilingual conversations, data retention jobs.

**Out of scope (v1):** see section 17.

---

## 3. Glossary

| Term | Meaning |
| --- | --- |
| Company | Tenant. Identified publicly by `slug` (company token) and internally by `id`. Created only by a platform super admin; status `active` or `suspended`. |
| Platform super admin | Operator account of the platform, predefined at deployment. Creates, suspends and reactivates companies. Has no access to tenant business data. |
| Company user | A person in a company who signs in through the identity provider. Roles: `company_admin` (manages the company, its users and API keys) and `staff` (day-to-day operations). |
| API client | A system that calls the API with an API key: the company's own system, a WhatsApp bridge, a web widget, a partner app. |
| Identity provider (IdP) | Keycloak, the OAuth 2.0 / OpenID Connect authorization server that authenticates people and issues JWT access tokens. The API only validates tokens. |
| Access token | Short-lived signed JWT issued by the IdP and sent as `Authorization: Bearer`. |
| API key | Long-lived secret credential for an API client, created by a company admin, limited by scopes, expiry and (for browser keys) allowed origins. |
| Principal | The authenticated caller of a request: platform admin, company user or API key, with its company and scopes. |
| Service category | Optional grouping of services. |
| Service | What the client books. Has slot type, duration, optional fee, required booking fields, policy overrides. |
| Resource | What the appointment occupies: a person (doctor, clerk) or an asset (table, room, desk). Has a capacity. Exactly one resource per appointment; a doctor and their cabinet count as one resource. |
| Provider | A resource of kind `person`, shown by name. |
| Location | A place such as a cabinet. A person resource has a default location, or one per schedule block. |
| Schedule block | Weekly working hours of a resource (weekday + time range + validity dates + optional location). |
| Schedule exception | Closed period (holiday, leave, blocked time) or extra opening. |
| Slot | A bookable interval for a service on a resource, computed, never stored. |
| Hold | A short temporary reservation of a slot (an appointment row in status `held`). |
| Appointment | A client's booking of a slot, with a state (section 5.2) and a reference code like `APT-7K3Q9M`. |
| Client | The person booking, identified per company by phone (E.164) and/or email. |
| Session | One conversation between a client and the system. |
| Reminder | A scheduled message asking the client to confirm. |
| Waitlist entry / offer | A client's request to be told when a slot frees up; an offer of a held slot to waiting clients. |
| Inbox item | A handoff or alert for staff. |
| Channel | `whatsapp`, `sms`, `email`, `chat`, `api`. |

---

## 4. Technology stack and repository layout

### 4.1 Decided stack

| Component | Choice |
| --- | --- |
| Language | Python 3.12, managed with `uv` |
| Web API | FastAPI, Pydantic v2, `uvicorn`; OpenAPI 3.1 generated from code, validated with `openapi-spec-validator` |
| Database | PostgreSQL 16; SQLAlchemy 2 (async, `asyncpg`); Alembic migrations |
| Identity provider | Keycloak 26 or later, self-hosted in the EU, its own PostgreSQL database; Organizations feature enabled. The API is an OAuth 2.0 resource server only: never build a custom authorization server |
| Token validation | `PyJWT[crypto]` with a cached JWKS client; Keycloak admin REST API through `httpx` behind `IdentityProviderPort` |
| Conversation orchestration | LangGraph; state in `langgraph-checkpoint-postgres` (psycopg 3 with `psycopg[binary]` for its libpq) |
| Language models | Provider-independent layer over LangChain chat models: `anthropic`, `bedrock`, `vertex`, `openai_compatible` (Mistral, vLLM …), `ollama`. Anthropic in development |
| Observability | Langfuse (self-hosted, EU) via OpenTelemetry (`opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`); structured JSON logs |
| WhatsApp and SMS | Twilio or a similar provider, behind a `MessagingPort` |
| Email | Brevo, behind an `EmailPort` |
| Jobs and scheduling | A worker process polling due rows with `SELECT … FOR UPDATE SKIP LOCKED` (reminders, holds, waitlist offers, webhooks, retention) |
| Helper libraries | `lingua-language-detector` (language), `dateparser` (dates), `rapidfuzz` (name matching), `phonenumbers` (E.164), `hashlib` SHA-256 for API key hashes, `cryptography` AES-256-GCM for webhook secrets at rest (already required by `PyJWT[crypto]`) (keys carry ≥ 178 bits of entropy, so a slow password hash is unnecessary), `typer` for the admin CLI |
| Testing | `pytest`, `pytest-asyncio`, `testcontainers[postgres]`, `hypothesis`, `time-machine`, `respx`, `schemathesis` (contract), `pytest-cov`, `pyyaml` + `types-pyyaml` (deployment configuration tests); load tests with `k6` (pinned `grafana/k6` image, no Python dependency) |
| Quality | `ruff` (lint + format), `mypy --strict`; supply chain: `pip-audit` (locked dependencies), `bandit[toml]` (source) |
| Hosting | EU only; Docker images; `docker-compose.yml` for local Postgres, Keycloak and Langfuse |

### 4.2 Repository layout

```
.
├── SPEC.md                    # this file
├── AGENTS.md                  # working rules loaded by pi every session
├── pyproject.toml
├── docker-compose.yml         # postgres:16, keycloak (from Phase 2), langfuse (from Phase 9)
├── deploy/                    # Dockerfiles, compose files, edge, observability, secrets (see DEPLOYMENT.md 18)
│   └── keycloak/              # realm exports: platform-realm.json, customers-realm.json, test-realm.json
├── alembic/                   # migrations
├── src/appointments/
│   ├── main.py                # FastAPI app factory
│   ├── config.py              # settings (pydantic-settings)
│   ├── api/                   # routers: admin, staff, booking, conversation, inbound
│   ├── auth/                  # JWT validation, API keys, principals, scopes, client tokens, tenancy context
│   ├── cli.py                 # admin CLI: bootstrap-platform-admin
│   ├── domain/                # pure logic: entities, state machine, policies, slots
│   ├── services/              # use cases: booking, waitlist, reminders, notifications ...
│   ├── db/                    # SQLAlchemy models, repositories, session with RLS setting
│   ├── ports/                 # Clock, Random, MessagingPort, EmailPort, ChatModelFactory, IdentityProviderPort
│   ├── adapters/              # twilio, brevo, model providers, system clock
│   ├── conversation/          # LangGraph graph, nodes, prompts, model registry
│   ├── worker/                # job runner and jobs
│   └── observability/         # logging, tracing
└── tests/
    ├── unit/  integration/  api/  conversation/  concurrency/  eval/
    └── fakes/                 # FakeClock, FakeMessaging, FakeEmail, FakeChatModel
```

### 4.3 Ports (interfaces with fakes)

| Port | Methods (minimum) | Fake behaviour |
| --- | --- | --- |
| `Clock` | `now() -> datetime (UTC)` | Fixed, advanceable |
| `RandomSource` | `token(n)`, `digits(n)`, `choice(alphabet, n)` (reference codes) | Seeded |
| `MessagingPort` | `send_whatsapp(to, template, vars)`, `send_whatsapp_text(to, text)` (free-form reply inside the 24-hour window the client's message opened; Phase 8), `send_sms(to, text)`; parse inbound and status callbacks | Records sent messages; can be set to fail per channel |
| `EmailPort` | `send(to, subject, body)` | Records; can fail |
| `ChatModelFactory` | `for_node(node, company_id, escalation=False) -> ChatModel` (`escalation`: the node's `escalation_model`, else the `escalate` node's model); `ChatModel.structured(schema, system, user)` returns validated Pydantic output or raises `ModelUnavailableError` (no model, or every model failed) / `InvalidModelOutputError` (answer not in the schema) | Returns `FakeChatModel` with scripted outputs, per node if scripted so (Phase 8: `RegistryChatModelFactory` builds LangChain models from the registry, 12.3) |
| `LanguageDetector` | `detect(text) -> (lang, confidence)` | Table-driven |
| `IdentityProviderPort` | `create_organization(company)`, `invite_user(org, email, role)`, `set_roles(user, roles)`, `disable_user(user)`, `create_platform_admin(email)`, `list_platform_admins()` | Records calls; returns fake ids |
| `JwksSource` | `get_signing_key(kid)` | Serves keys of a locally generated test key pair |
| `WebhookSender` | `post(url, body, headers) -> status`; raises `WebhookSendError` without a response | httpx adapter tested with `respx` |
| `CapacityFreedHook` | `capacity_freed(conn, appointment)`: an appointment released its slot (cancel, reschedule, hold release), inside that transaction | Records; can fail (atomicity tests). From Phase 7 `services.waitlist.Waitlist` offers the slot to the waitlist (Flow D) |

---

## 5. Domain model and state machines

### 5.1 Entities (persistent)

Company, CompanyUser, ApiKey, SecurityEvent, WebhookEndpoint, WebhookDelivery, ModelAssignment, ServiceCategory, Service, Location, Resource, ServiceResource, ScheduleBlock, ScheduleException, StayRule, Client, ClientConsent, ClientVerification, Appointment, AppointmentEvent, Reminder, WaitlistEntry, WaitlistOffer, Session, Message, FaqEntry, MessageTemplate, Notification, InboxItem. Columns are in section 11.

### 5.2 Appointment states

| From | To | Trigger | Actor |
| --- | --- | --- | --- |
| (new) | `held` | Client picks a slot (or system holds a slot for a waitlist offer) | client / system |
| `held` | `booked` | Client confirms the summary; waitlist offer accepted | client |
| `held` | `expired` | Hold time passes or session abandoned | system |
| `booked` | `confirmed` | Client confirms the reminder | client |
| `booked` | `cancelled` | Client or staff cancels; auto-cancel at deadline | client / staff / system |
| `confirmed` | `cancelled` | Client or staff cancels | client / staff |
| `booked`, `confirmed` | `cancelled` (reason `rescheduled`) | Reschedule committed: new appointment `booked`, old cancelled in the same transaction | client / staff |
| `booked`, `confirmed` | `completed` | Staff marks attended (API), after start time | staff |
| `booked`, `confirmed` | `no_show` | Staff marks not attended (API), after start time | staff |

Final states: `expired`, `cancelled`, `completed`, `no_show`. Any other transition is rejected with `invalid_transition`. A state-machine module in `domain/` owns this table; unit tests cover every allowed and a sample of forbidden transitions.

### 5.3 Waitlist states

Entry: `waiting → offered → fulfilled`; `offered → waiting` after decline, timeout or taken by another client; `waiting | offered → withdrawn | expired`.
Offer: `open → accepted | declined | expired | taken`.
`domain/waitlist.py` owns both tables (unit-tested like 5.2); any other change is `invalid_transition`.

---

## 6. Business rules

Each rule is testable; tests reference the id.

| Id | Rule |
| --- | --- |
| BR-01 | **Slot generation.** Slots = resource schedule blocks (valid on the date, in the company time zone) − closed exceptions + extra openings − active appointments (`held`, `booked`, `confirmed`), cut into service duration + buffer, aligned to the block start. |
| BR-02 | **Capacity.** A resource serves up to `capacity` concurrent appointments. Free capacity = capacity − overlapping active appointments. Restaurant tables also require `party_size ≤ seats`. |
| BR-03 | **Booking window.** A slot must start at least `min_lead_minutes` after now and no later than `max_horizon_days` ahead. |
| BR-04 | **Hold and atomic commit.** Choosing a slot creates a hold lasting `hold_minutes`. Committing turns the held row into `booked` in one transaction. The database rejects double booking (section 11.3). Expired holds are released before each booking attempt and by a job every minute. |
| BR-05 | **Slots shown.** At most `slots_shown` slots, nearest first, filterable by day, part of day, provider or resource. Hotel services instead return every room free for the whole stay. |
| BR-06 | **Time zones.** Store UTC; show the company time zone, named in every client message. |
| BR-07 | **Client identity.** A client needs a phone (E.164) or an email; a phone is required for WhatsApp/SMS. Reading or changing an existing appointment through Booking/Conversation requires a client token obtained with a one-time 6-digit code (valid 10 min, max 5 attempts). Inbound WhatsApp/SMS from the client's own number counts as verified for appointments linked to that number. |
| BR-08 | **Per-client limit.** At most `max_active_per_client_service` active appointments per client per service. |
| BR-09 | **Reminder timing.** Company default offsets (e.g. 1440 and 120 min before), overridable per service. Offsets already past at booking time are skipped. Reminders falling in quiet hours (`21:00–08:00` default, company time) move to the end of quiet hours, unless that is after the appointment start, in which case they are sent at the start of quiet hours. |
| BR-10 | **Confirmation deadline.** If not confirmed `confirmation_deadline_minutes` before start, the service's `deadline_policy` applies: `auto_cancel` (cancel, release, offer to waitlist, notify client) or `keep_unconfirmed` (keep `booked`, create inbox item `unconfirmed`). |
| BR-11 | **Cancellation cutoff.** Clients can cancel or reschedule until `cancellation_cutoff_minutes` before start; later attempts get `past_cutoff` and an inbox item `past_cutoff`. Staff are not limited. |
| BR-12 | **Consent.** No message on a channel without recorded consent for it (timestamp + source). Transactional replies inside a conversation the client started on that channel count as consented. |
| BR-13 | **Language.** Detect the client's language, store it on the client, reply in it. Templates are stored per language. Languages in `pivot_languages` are translated through English. Unsupported → company default. |
| BR-14 | **Fee display.** A service fee (price, deposit or no-show fee, with currency) is shown in slot lists, the summary and the confirmation. No payment processing: staff record payment status (`unpaid`, `partly_paid`, `paid`, `refunded`) and amount. |
| BR-15 | **No-show restriction.** Staff mark past appointments `completed` or `no_show` via API; nothing is marked automatically. No-shows count over a rolling window; prepaid (fully or partly) no-shows do not count when `prepaid_exempt`. Actions by count per policy (warn, limit active bookings, block online booking). Staff can clear a no-show or a restriction. A blocked client starting a session or booking gets `client_restricted` and the company's instructions. |
| BR-16 | **Waitlist.** Clients can join a waitlist (service, optional resource, date range, preferred times). Freed capacity is matched per the waitlist policy (mode, priority, batch size, offer window, waitlist-first period). Max `max_waitlist_per_client` active entries. Only for a range with a scheduled slot (Flow D). |
| BR-17 | **Hotel stay rules.** Night-range services search by check-in, check-out, guests and return rooms free for every night. Stay rules per room type and arrival date: min/max nights, closed to arrival, closed to departure, min/max advance days. Rules apply to new bookings only. |
| BR-18 | **Resource location.** In `fixed` mode a person uses `default_location_id`; in `per_schedule_block` mode each block names its location. Two schedule blocks may not put two resources in one location at overlapping times on the same weekday and dates. |
| BR-19 | **Platform super admin.** Predefined at deployment with the bootstrap CLI (section 10.4); at least two should exist (break-glass). Lives in a separate IdP realm `platform`, MFA mandatory. May create, update, suspend and reactivate companies, invite a company's admins and read security events. Has no tenant scopes, so it cannot read or change appointments, clients, conversations or catalogues. |
| BR-20 | **Company accounts.** Only a platform super admin creates a company, together with its IdP organization and the invitation of its first `company_admin`. A `suspended` company: all its user tokens and API keys are refused with 403 `company_suspended` within 60 s; its jobs send no messages; data is kept (suspension itself deletes nothing; the retention periods of section 14 still apply). Reactivation restores access. |
| BR-21 | **User authentication.** People sign in only through the IdP with OAuth 2.0 Authorization Code + PKCE (S256), or the Device Authorization Grant for command-line tools. The password grant and the implicit grant are disabled. MFA (TOTP or WebAuthn) is required for platform admins and company admins. Access tokens live 5 minutes; refresh tokens rotate on every use and a reused refresh token revokes the session. |
| BR-22 | **Token validation.** The API accepts an access token only if every check of section 10.4 passes. The company comes only from the token's organization claim (or the API key's record), never from the request body or path. A disabled user or suspended company is refused within 60 s even while the token is unexpired. |
| BR-23 | **API keys.** Only a signed-in company user with `admin` scope creates, rotates and revokes keys. Scopes are a subset of the creator's scopes and of `admin`, `staff`, `booking`, `conversation`. Keys are shown once, stored as a SHA-256 hash, expire (default 365 days, max 730), and rotate with a grace period (default 24 h). Publishable keys for browsers carry only `conversation` and must match an allowed `Origin`. Operations that create credentials or touch personal data in bulk (users, API keys, webhook endpoints, GDPR export and erasure) require a user token: an API key, even with `admin` scope, gets 403 `user_token_required`. |
| BR-24 | **Security events.** Event types: `company_created`, `company_suspended`, `company_reactivated`, `user_invited`, `user_roles_changed`, `user_disabled`, `user_enabled`, `user_removed`, `api_key_created`, `api_key_rotated`, `api_key_revoked`, `api_key_revoked_used`, `api_key_expired_used`, `repeated_authentication_failures` (10 failed authentications from one source IP within 5 minutes, one event per burst, no company). Details carry ids, never emails, tokens or secrets. Company creation, suspension and reactivation; user invitation, role change and disabling; API key creation, rotation and revocation; use of a revoked or expired key; repeated authentication failures from one source are written to `security_events` with actor, time, source IP and outcome. Companies read their own events; platform admins read all. |

---

## 7. Configurable policies and defaults

Set per company through the Admin API; services may override fields marked *(service)*. All defaults below are confirmed.

| Policy | Field | Default |
| --- | --- | --- |
| Hold | `hold_minutes` *(service)* | 5 |
| Booking window | `min_lead_minutes` *(service)* / `max_horizon_days` *(service)* | 120 / 60 |
| Slots shown | `slots_shown` | 6 |
| Reminders | `reminder_offsets_minutes` *(service)* | `[1440, 120]` |
| Quiet hours | `quiet_hours_start` / `quiet_hours_end` | 21:00 / 08:00 |
| Confirmation | `confirmation_deadline_minutes` *(service)*, `deadline_policy` *(service)* | 120, `keep_unconfirmed` |
| Cancellation | `cancellation_cutoff_minutes` *(service)* | 120 |
| Client limits | `max_active_per_client_service` *(service)*, `max_waitlist_per_client` | 2, 3 |
| Notification fallback | `notification_fallback` | `[whatsapp, sms, email]` |
| Session | `session_idle_minutes`, `max_turns_per_session` | 15, 30 |
| Location | `location_mode` | `fixed` |
| No-show *(service)* | `counts_late_cancellation` | false |
| | `window_months` | 12 |
| | `actions` | 1 → warn; 2 → limit active bookings to 1; 4 → block online booking until the count drops |
| | `prepaid_exempt` | true |
| Waitlist *(service)* | `offer_mode` | `batch` (`sequential`, `batch`, `broadcast`) |
| | `batch_size` | 5 |
| | `priority` | `longest_waiting` (`most_recent`) |
| | offer window | 30 min if the slot starts within 24 h, else 240 min |
| | `max_offers_per_entry_per_day` | 1 |
| | `waitlist_first` | true: the freed slot is held for the waitlist for one offer window before it becomes public |
| Hotel | search mode | dates first; rooms shown individually; no stay rules set (1-night minimum) |
| Languages | `supported_languages` / `pivot_languages` | empty = any / empty |
| Retention | section 14 | — |

Policy resolution: `service override ?? company default`. A `domain/policies.py` function resolves the effective policy; unit-test it.

---

## 8. Flows

### Flow A — Booking conversation

Preconditions: valid company token, company active, at least one bookable service.

1. Client opens a session (Conversation API or inbound WhatsApp). Validate company; find or create the client by phone/email; check BR-15 restriction.
2. Greet with the company name; offer the most common services as quick replies; ask how to help.
3. Client writes free text, e.g. "cardiology tomorrow afternoon". Extract intent (`book`, `cancel`, `reschedule`, `question`, `reminder_reply`, `other`), service, date phrase, provider, booking fields.
4. Missing or ambiguous service → list services by category, ask to pick. After 3 unrecognised answers → A5.
5. Ask for any required booking fields still missing.
6. No provider/resource named → list those delivering the service; client picks one, several or "any". Show up to `slots_shown` slots with date, time, time zone, resource, fee (BR-05, BR-14). Hotel: ask stay dates and guests, show free rooms (BR-17).
7. Client picks a slot → create a hold (BR-04).
8. Show a summary (service, time, resource, location, fee, contact, cancellation policy); ask to confirm.
9. Client confirms → commit (`booked`).
10. Reply with confirmation in chat; send confirmation notification (section 9).
11. Schedule reminders (Flow B); close the session.

Alternates: **A1** no availability → nearest dates, other resources, or join waitlist (Flow D). **A2** commit fails (`hold_expired`, `slot_taken`) → apologise, show nearest alternatives, back to 7. **A3** cancel/reschedule intent → Flow C. **A4** question → answer from company FAQ, return to the step. **A5** 3 unrecognised turns or escalation failed → inbox item `not_understood`/`handoff`, tell the client staff will contact them, close (`handed_off`). **A6** idle `session_idle_minutes` → release hold, close. **A7** existing active appointment for the service → show it; keep, reschedule or book another (BR-08). **A8** invalid/inactive token → generic error. **A9** client changes mind at summary → release hold, back to 6 or 4.

Postconditions: appointment `booked`, reminders scheduled, client has reference code.

### Flow B — Reminder and confirmation

Trigger: worker finds a due reminder for a `booked` appointment.

1. Send on the first channel of the fallback order with consent (BR-12), with details and options Confirm / Cancel / Reschedule (WhatsApp buttons; SMS keywords `1`/`2`/`3`; email links).
2. Delivery failure (status callback or send error) → next channel.
3. Reply matched to the appointment by thread or reference; if the client has several upcoming appointments and the match is unclear, ask which.
4. Confirm → `confirmed`; thank-you; skip remaining reminders except a same-day one if configured.
5. Cancel → Flow C cancel (cutoff applies).
6. Reschedule → Flow C reschedule.
7. Unclear → repeat the options once; still unclear → stays `booked`, inbox item `unclear_reply`.
No reply → next offset if any; at the deadline apply BR-10. Replies after the start time are not confirmations. Each reminder row is sent at most once (idempotent).

### Flow C — Cancel and reschedule

Entry: chat intent, link in a message, reminder reply, or Staff API.

Cancel: verify client (BR-07); pick the appointment if several; check cutoff (BR-11); confirm; `cancelled`, release slot → waitlist (Flow D), cancel reminders, notify client (and webhook).

Reschedule: verify; check cutoff; show slots for the same service, defaulting to the same resource; hold new slot; confirm; in one transaction commit the new appointment (`booked`, `rescheduled_from_id` set) and cancel the old one (reason `rescheduled`); reschedule reminders; offer the old slot to the waitlist; notify.

Company-initiated: when a closed schedule exception overlaps active appointments, the Admin/Staff API returns them; staff trigger "changed by company" notifications offering a new slot or cancellation.

### Flow D — Waitlist

Join: from A1 or a direct request. Record entry; confirm with active-until date and how to leave. Limits per BR-16. Only scheduled times can free up, so the wanted range must contain a slot of the schedule (weekly blocks minus closures plus extra openings, in the booking window, at a preferred time; free or taken); a range wholly outside it (a closed day, after hours) is refused.

Offer:
1. Capacity frees up (cancel, auto-cancel, reschedule, expired hold, new schedule block or extra opening).
2. Find matching active entries (service, resource preference, date range, preferred times, party size) in policy order.
3. If `waitlist_first`, create a hold with `hold_purpose = waitlist_offer` and no client, lasting the offer window.
4. Send offers to 1 (`sequential`), `batch_size` (`batch`) or all (`broadcast`) matching entries, respecting `max_offers_per_entry_per_day`, consent and quiet hours.
5. First to accept: the hold gets the client and becomes `booked` (as Flow A 9–11); the entry is `fulfilled`; other open offers for that hold become `taken` and those clients are told; their entries return to `waiting`.
6. Declines and timeouts: offer the next entries; when none remain, release the hold (slot becomes public).
End: fulfilled, withdrawn, or expired at the end of its date range (client told).

### Flow E — Company onboarding and access

1. **Bootstrap (once per deployment):** the operator imports the IdP realm exports and runs `appointments bootstrap-platform-admin --email ops@example.eu`. The command creates the user in the `platform` realm with required actions *update password* and *configure MFA*, and is a no-op if a platform admin already exists (unless `--additional`).
2. The platform admin signs in (Authorization Code + PKCE, MFA) and calls `POST /v1/platform/companies` with the company details and the first admin's email.
3. The system creates the company row, creates the IdP organization, stores its id on the company, and has the IdP send the invitation email (set password, configure MFA). A security event is written.
4. The company admin accepts, signs in in the `customers` realm, and receives access tokens carrying the organization and role `company_admin`.
5. The company admin configures the company (Admin API), invites more users (`POST /v1/users`, role `company_admin` or `staff`), and creates API keys for each API client (`POST /v1/api-keys`), receiving each secret once.
6. API clients call the API with their keys; people keep using tokens.
7. Lifecycle: rotate keys before expiry (admins are emailed 14 days before); revoke a leaked key at once; the last active `company_admin` cannot be removed or demoted; a platform admin can invite a replacement admin if a company loses all admins; a platform admin can suspend and reactivate the company.

---

## 9. Notifications

Every message is rendered from a template per company, key, channel and language. Placeholders: `{{company}}`, `{{service}}`, `{{resource}}`, `{{start_local}}`, `{{time_zone}}`, `{{location}}`, `{{fee}}`, `{{reference_code}}`, `{{cancel_link}}`, `{{reschedule_link}}`, `{{offer_deadline}}`; only for their own key: `{{code}}`, `{{code_minutes}}` (`verification_code`), `{{alert_kind}}`, `{{summary}}`, `{{client_contact}}` (`staff_alert`), `{{agenda}}` (`daily_agenda`), `{{appointments}}` (`which_appointment`), `{{waitlist_from}}`, `{{waitlist_until}}` (`waitlist_joined`, `waitlist_expired`: the wanted range in company wall time). Services marked `sensitive` use generic wording (no specialty) on SMS and lock-screen previews. Business-initiated WhatsApp messages use the template's approved `whatsapp_template_name`.

Rendering (Phase 5): the template is looked up in the client's language, then the company's `default_language`, then a built-in English default that exists for every key and channel (`domain/templates.py`). Missing values render empty. `{{start_local}}` is the wall time in the company zone as `2026-03-03 09:00`; `{{time_zone}}` is the IANA name, and defaults write `{{start_local}} ({{time_zone}})`. For a `sensitive` service, `{{service}}` and `{{resource}}` render as a generic word ("appointment", "programare" in Romanian) on SMS and WhatsApp; email keeps the details. `{{cancel_link}}` and `{{reschedule_link}}` are `PUBLIC_BASE_URL/v1/appointments/by-reference/{reference_code}` (no confirm link in v1; email reminders confirm by reply). WhatsApp sends the template name (`whatsapp_template_name`, else the key) with the values of the placeholders its body uses; reminder buttons carry the payload `<confirm|cancel|reschedule>:<reference_code>`.

| Key | Recipient | Channel | Content |
| --- | --- | --- | --- |
| `booking_confirmed` | Client | Preferred | Reference, service, time + zone, resource, address, fee, what to bring, cancellation policy, links, `.ics` (email) |
| `reminder` | Client | Fallback order | Same details + Confirm / Cancel / Reschedule |
| `confirmation_received` | Client | Reply channel | Short thanks |
| `cancelled_by_client` | Client | Preferred | What was cancelled, rebook link |
| `auto_cancelled` | Client | Preferred | Reason, rebook link |
| `rescheduled` | Client | Preferred | Old and new time |
| `changed_by_company` | Client | Preferred | What changed, options |
| `waitlist_joined` | Client | Preferred | Service, range, active-until, how to leave |
| `waitlist_offer` | Client | Fallback order | Slot(s), fee, deadline, accept/decline |
| `waitlist_offer_taken` | Client | Fallback order | The offered slot was taken by another client; still on the waitlist |
| `waitlist_expired` | Client | Preferred | Expired, rebook link |
| `verification_code` | Client | Requested | 6-digit code, validity |
| `staff_alert` | Staff | Company inbox (email and/or API inbox + webhook), plus staff WhatsApp; SMS if WhatsApp unavailable | Kind, summary, client contact, links |
| `daily_agenda` | Staff | Company inbox | Next day's appointments with confirmation status |
| `past_cutoff` | Client | Reply channel | Too late to change online; the company will contact them |
| `reschedule_requested` | Client | Reply channel | Reschedule link (the conversation flow replaces it in Phase 8) |
| `which_appointment` | Client | Reply channel | The client's upcoming reminded appointments (`{{appointments}}`: reference and time); asks for the choice followed by the reference |

Delivery: each send creates a `notifications` row (`queued → sent → delivered | failed`, or `skipped` while the company is suspended; a provider `read` status counts as `delivered`). On failure, try the next channel in the fallback order that has consent and a contact. Status callbacks update rows by `provider_message_id`.

Outbox (Phase 5, migration `0008`): messages are queued as `notifications` rows in the transaction that causes them, with the placeholder values (`variables`), the remaining channels (`fallback`, `[{channel, to}]`, fixed when queued), `sensitive` and `send_after`; the worker renders and sends them. *Preferred* means the client's `preferred_channel` first, then the company's `notification_fallback`; keys sent in *fallback order* (`reminder`, `waitlist_offer`, `waitlist_offer_taken`) skip the preference. A channel needs the client's latest consent record for it to be granted and a contact (phone for WhatsApp/SMS, email for email); with none, nothing is queued and an INFO log line (ids only) records it. A send error marks the row `failed` and queues the next channel; a `failed`/`undelivered` status callback on a `sent` row does the same, once. *Reply channel* messages go back on the channel the client wrote from and count as consented (BR-12). One-time codes are rendered from `verification_code` and sent at once, outside the outbox, so codes are never stored; the client requesting the code counts as consent for that channel. Staff alerts (Phase 5): every new inbox item queues `staff_alert` (company default language, no client consent needed) as an email to `inbox_email` and as a WhatsApp to `staff_whatsapp_e164` with SMS as its fallback (each only when set), and emits `inbox_item.created`. The daily agenda is queued from 18:00 company time, once per local day, for active companies with an `inbox_email`: one email line per next-day `booked`/`confirmed` appointment, `HH:MM resource, service, reference: confirmed|not confirmed`, or `No appointments.`. Client cancels are confirmed with `cancelled_by_client` (staff cancels notify nothing until staff send `changed_by_company`); reschedules with `rescheduled`.

---

## 10. Web API

### 10.1 Conventions

- Base path `/v1`; REST + JSON; OpenAPI 3.1 generated by FastAPI and committed as `openapi.json` in CI artefacts.
- Auth: `Authorization: Bearer <credential>`, where the credential is either a JWT access token from the IdP (people) or an API key starting with `apk_` (API clients). Details in 10.4. Each route declares accepted scopes and whether it needs a user token; wrong scope → 403 `insufficient_scope`.
- Scopes: `platform` (platform admins only), `admin`, `staff`, `booking`, `conversation` (company principals).
- Tenancy: the principal's company id is set per transaction with `SET LOCAL app.company_id = '<uuid>'` (row-level security, section 11.4). Platform routes run as a separate database role without tenant data access.
- Client token: `X-Client-Token` for client-facing actions on existing appointments (BR-07).
- Errors: `application/problem+json` (RFC 9457) with a machine-readable `code` (codes listed in 10.3). `type` is `about:blank`; `title` is the HTTP reason phrase; `instance` is the request path. Request validation errors (422) and unsupported methods (405) use `invalid_request`; validation errors list `errors[]` (`loc`, `msg`, `type`) and never echo input values.
- Request id: every response carries `X-Request-ID`. A client-supplied value matching `^[A-Za-z0-9._-]{1,64}$` is reused, otherwise a new one is generated; every log line of the request carries it as `request_id`.
- Idempotency: creating POSTs accept `Idempotency-Key` (UUID). Same key + same body within 24 h returns the stored response; same key + different body → 422 `idempotency_mismatch`. Keys are scoped to the principal's company; reusing a key on another method or path is also a mismatch; bodies are compared after parsing (formatting and key order do not matter); requests that fail are not stored; after 24 h the key is free again; of two concurrent first uses of a key, the one that stores its response second is rolled back and answers the stored response (or `idempotency_mismatch`). Stored in `idempotency_keys` (11.2).
- Concurrency: appointments carry `version` (every change increments it); mutating calls accept `If-Match: <version>` (the number, optionally in double quotes; anything else → 422 `invalid_request`); mismatch → 412 `version_mismatch`.
- Pagination: `cursor` + `limit` (default 50, 1–200, else 422 `invalid_request`) → `{items, next_cursor}`. Cursors are opaque (keyset on the list's sort order, so pages stay stable under inserts); a malformed cursor → 422 `invalid_request`; `next_cursor` is null on the last page.
- Times: RFC 3339 with offset; responses include `time_zone` where relevant.
- Rate limits: per key and per client phone for OTP; 429 `rate_limited` with `Retry-After` (seconds until the window resets). OTP: 3 `POST /v1/client-verifications` per phone (or email) per company per fixed 10-minute window, counted per API process, the same for unknown contacts. API keys: 600 requests per minute for secret keys, 60 for publishable keys (`API_KEY_RATE_LIMIT_PER_MINUTE`, `PUBLISHABLE_KEY_RATE_LIMIT_PER_MINUTE`), fixed one-minute windows counted per API process; the edge adds per-IP limits (DEPLOYMENT.md 10). Each process tracks at most 10,000 counters per limit: a full table drops counters of past windows, never live ones, and a new key that still does not fit gets 429 `rate_limited` until the window resets (flooding it cannot reset anyone's limit).

### 10.2 Endpoints

**Platform** (`platform`, platform admin token only)

| Method & path | Purpose |
| --- | --- |
| `GET/POST /v1/platform/companies` | List all companies; create a company + IdP organization + invite first admin (`{name, slug, time_zone, default_language, admin_email}`; `time_zone` defaults to `Europe/Bucharest`). The slug is checked before any IdP call (taken → 409 `already_exists`); any IdP failure rolls the company back (500). Platform POSTs do not take `Idempotency-Key` (keys are stored per company) |
| `GET/PATCH /v1/platform/companies/{id}` | Read or update `name`, `time_zone`, `default_language`; the slug (the organization alias) never changes |
| `POST /v1/platform/companies/{id}/suspend`, `/reactivate` | Change company status (`{reason}`, required for suspend); repeating the current status is a no-op without a new event |
| `POST /v1/platform/companies/{id}/admins` | Invite an additional or replacement `company_admin` (`{email}`; an existing user of the company → 409 `already_exists`) |
| `GET /v1/platform/security-events` | All security events, filter by company, type, period |

**Identity** (any principal)

| Method & path | Purpose |
| --- | --- |
| `GET /v1/me` | Principal type, subject, company, roles, scopes, credential expiry |

**Company users and API keys** (`admin`, user token only — API keys get 403 `user_token_required`)

| Method & path | Purpose |
| --- | --- |
| `GET/POST /v1/users` | List users; invite `{email, roles}` through the IdP (the user is created or reused, gets the roles, joins the organization and is emailed *update password* and *verify email*; listed `invited`); an existing email in the company → 409 `already_exists` |
| `PATCH/DELETE /v1/users/{id}` | PATCH `{roles?, status?: active|disabled}`: change roles, disable or re-enable (an `invited` user becomes `active` only by signing in; setting it by hand → 409 `invalid_transition`). DELETE removes the user from the organization and disables the account; the row stays `disabled` (API keys reference their creator). 422 `last_admin` when the change would leave no active `company_admin` (invited admins do not count) |
| `GET/POST /v1/api-keys` | List keys (never secrets or hashes), newest first; create `{name, kind, scopes, expires_at?, allowed_origins?}`; secret shown once. 422 `invalid_request` when scopes are not a subset of the creator's scopes, a publishable key has other scopes than `conversation` or no `allowed_origins` (`scheme://host[:port]`), a secret key has `allowed_origins`, or `expires_at` is not in the future or more than 730 days ahead |
| `POST /v1/api-keys/{id}/rotate` | `{grace_hours?}` (default 24, 0–720). New key with the same name, kind, scopes and origins, a fresh 365-day expiry and `rotated_from_id`; the old key's `expires_at` becomes the earlier of its expiry and now + grace. Revoked or expired keys → 409 `invalid_transition` |
| `DELETE /v1/api-keys/{id}` | Revoke at once (repeating it is a no-op) |
| `GET /v1/security-events` | The company's own security events, newest first; filters `event_type`, `since` (inclusive), `until` (exclusive) |

**Admin** (`admin`, user token or API key unless noted; some readable by other scopes as noted)

| Method & path | Purpose |
| --- | --- |
| `GET/PATCH /v1/company` | Settings and policy defaults. PATCH: fields left out stay unchanged; only `inbox_email` and `staff_whatsapp_e164` may be set to null; `no_show_policy`, `waitlist_policy`, `retention_policy` are replaced whole; name, slug and status change only through the platform API |
| `GET/POST /v1/service-categories`, `PATCH/DELETE /v1/service-categories/{id}` | Categories (GET also booking, conversation); DELETE leaves its services uncategorised |
| `GET/POST /v1/services`, `GET/PATCH/DELETE /v1/services/{id}` | Services (GET also booking, conversation; DELETE deactivates; list filters `active`, `category_id`). Interval services need `duration_minutes`, night-range services `check_in_time` and `check_out_time`; `fee_amount`, `fee_currency` (ISO 4217) and `fee_kind` go together. `required_fields`: `[{key, label, type: text|number|date|phone|email, sensitive}]`. Policy overrides are the SPEC 7 *(service)* fields; null means the company default. PATCH merges into the stored service and validates the whole |
| `GET/PUT /v1/services/{id}/resources` | Resources delivering a service (GET also booking, conversation); PUT `{resource_ids}` replaces the set; unknown ids → 422 |
| `GET/POST /v1/resources`, `GET/PATCH/DELETE /v1/resources/{id}` | Resources (GET also staff); `capacity` ≥ 1; DELETE deactivates (appointments and schedules keep referring to it). In `fixed` location mode a new `default_location_id` moves the resource's schedule blocks too (409 `location_conflict` if that clashes) |
| `GET/POST /v1/resources/{id}/schedule-blocks`, `DELETE /v1/schedule-blocks/{id}` | Weekly hours `{weekday 1–7, start, end (HH:MM, end may be 24:00), valid_from, valid_to? (inclusive, open-ended if absent), location_id?}`; 409 `schedule_overlap` / `location_conflict`. BR-18: in `fixed` mode the block takes the resource's default location (giving one → 422); in `per_schedule_block` mode a person's block must name its location (422 otherwise) |
| `GET/POST /v1/schedule-exceptions`, `DELETE /v1/schedule-exceptions/{id}` | Closed periods / extra openings (also staff) `{resource_id? (none = whole company), kind, start, end, reason?}`; POST returns `affected_appointments`: active (`held`, `booked`, `confirmed`) appointments overlapping a closure |
| `GET/POST /v1/locations`, `PATCH/DELETE /v1/locations/{id}` | Locations (GET also staff); DELETE → 409 `in_use` while a resource or schedule block refers to it |
| `GET/POST /v1/stay-rules`, `DELETE /v1/stay-rules/{id}` | Hotel stay rules for arrivals `date_from`–`date_to` (inclusive) per `room_type`; min ≤ max; 409 `stay_rule_overlap` for overlapping dates of one room type |
| `GET/PUT /v1/message-templates`, `POST /v1/message-templates/translate` | Templates; PUT upserts one template per (key, channel, language): keys of section 9, placeholders of section 9 only, email needs a subject, `whatsapp_template_name` only on WhatsApp; admin-written templates default to `approved`. Translation job creates unapproved drafts (Phase 9, T-P9-05; details in the Phase 9 decisions) |
| `GET/POST /v1/faq-entries`, `PATCH/DELETE /v1/faq-entries/{id}` | FAQ for the answer node |
| `GET/POST /v1/webhook-endpoints`, `PATCH/DELETE /v1/webhook-endpoints/{id}` | Webhooks; https only, public hosts only (`localhost` or a non-public IP address → 422 `invalid_request`); `event_types` from the list below; signing secret (`whsec_…`) shown once, stored AES-256-GCM-encrypted with `WEBHOOK_SECRET_ENCRYPTION_KEY`; DELETE deactivates (the delivery log refers to it); user token only |
| `GET /v1/webhook-deliveries`, `POST /v1/webhook-deliveries/{id}/retry` | Delivery log, dead letters (filters `status`, `endpoint_id`); retry requeues a `dead` or `retrying` delivery: `pending`, `attempts` 0, due now, same event id (other statuses → 409 `invalid_transition`) |
| `GET /v1/model-registry`, `PUT/DELETE /v1/model-registry/{node}` | Effective models per node (`source: company|global`); PUT upserts the company override for a node of 12.3 (`openai_compatible` needs `base_url`); DELETE removes it (404 if none) and the global row applies again |
| `GET /v1/clients/{id}/export`, `POST /v1/clients/{id}/erasure` | GDPR export and erasure; user token only |

**Conversation** (`conversation`)

| Method & path | Purpose |
| --- | --- |
| `POST /v1/sessions` | Start: `{channel, client, language?, first_message?}` → `SessionTurn` |
| `POST /v1/sessions/{id}/messages` | `{text}` or `{quick_reply_id}` → `SessionTurn` (messages, quick replies, slots, stay options, summary, appointment) |
| `GET /v1/sessions/{id}` | Session (also staff) |
| `POST /v1/sessions/{id}/close` | Close; release holds |

Conversation details (Phase 8): start `{channel: chat|whatsapp|sms|email, client: {phone?, email?, name?}, language?, first_message?, preferred_channel?, consents?}` → 201 `SessionTurn`; the client is found or created as for holds; a blocked client → 422 `client_restricted` with the company's instructions (BR-15, company default no-show policy) and no session; `language` defaults to the client's, else the company's `default_language`, and is stored on the client (BR-13); `preferred_channel` and `consents` as for `POST /v1/appointments`, recorded with source `conversation`. `Idempotency-Key` is checked before the start and its response stored after (the first stored response wins a race). `SessionTurn` = `{session: {id, status, channel, language, client_id, turns, started_at, last_activity_at, ended_at}, messages: [{role: assistant, text}], quick_replies: [{id, label, group}], slots: [availability slot + quick_reply_id], stay_options, fee, time_zone, summary: {service, resource, start, end, time_zone, location, fee, contact, cancellation_cutoff_minutes} | null, appointment: {id, reference_code, status, start, end, time_zone} | null}`. Messages take exactly one of `{text}` and `{quick_reply_id}`; a quick reply not offered in the previous turn → 422 `invalid_request`; a session that is not `open` → 409 `session_closed`; a message while another turn of the session is running (started less than 2 minutes ago) → 409 `session_busy`, not recorded and not counted. Slots are listed grouped by resource (resources in the order of their first slot, each one's times in time order; `slot:<n>` numbers follow that order); a slot quick reply's `label` is its time and its `group` the resource name, so the name is shown once above its times (`group` is null for other quick replies). Quick reply ids: `service:<id>`, `resource:<id>`, `resource:any`, `slot:<n>`, `confirm`, `change`, `waitlist:join`, `waitlist:no`. A booking or a waitlist join closes the session (`closed`). With the client's `X-Client-Token` at start the client counts as verified (BR-07; a token of another client → 401 `unauthorized`), as do sessions started by inbound WhatsApp/SMS from the client's own number; only a verified client is shown an existing appointment (A7). A message to an open session idle for `session_idle_minutes` expires it (holds released) and answers 409 `session_closed`. `GET` returns the session with its transcript `messages: [{role, content, created_at}]` (quick replies as `[<id>]`, sensitive field answers as `[sensitive]`); closing a finished session returns it unchanged. Holds made in a session carry its `session_id` and `created_via` = the session channel.

**Booking** (`booking`, `conversation`)

Who acts on an existing appointment (BR-07, BR-11): a principal with the `staff` scope acts for the company (no client token, no cutoff, cancel reason `staff_request`, audit actor the principal). Any other principal acts for a client and sends that client's `X-Client-Token` (missing, unknown or expired → 401 `unauthorized`); another client's appointment → 404; the audit actor is `client` with the client id. Client tokens (`ctk_…`) are valid 60 minutes.

| Method & path | Purpose |
| --- | --- |
| `GET /v1/availability` | `service_id`, `resource_id` (repeatable), `from`, `to`, `part_of_day`, `party_size`, `limit` → `{service_id, time_zone, fee: {amount, currency, kind} \| null, slots: [{start, end, resource_id, resource_name, location_id}], none_reason}`. Interval services only (night-range → 422 `invalid_request`); inactive or unknown service → 404. `from`/`to` are RFC 3339 with offset and bound the slot start `[from, to)` (`from` < `to`), defaulting to the booking window; `limit` 1–200, default `slots_shown`. Slot times are given in the company time zone. `part_of_day` by local start: `morning` < 12:00 ≤ `afternoon` < 17:00 ≤ `evening`. `none_reason` (null when slots exist), in precedence order: `no_resources` (no active resource for the service after the `resource_id` and `party_size ≤ seats` filters), `outside_booking_window` (the requested range lies wholly outside BR-03), `no_capacity` |
| `GET /v1/stay-availability` | `service_id`, `check_in`, `check_out` (dates, at least one night), `guests` (default 1) → `{service_id, time_zone, fee, check_in_at, check_out_at, nights, rooms: [{resource_id, name, room_type, seats}], none_reason}`, rooms by name. Night-range services only (interval → 422 `invalid_request`). The stay runs from `check_in` + `check_in_time` to `check_out` + `check_out_time` (company time); a room fits when `guests ≤ seats` (no seats = no limit) and is free when no closed exception overlaps the stay and fewer than `capacity` active appointments do; schedule blocks do not apply to night-range services. Check-in must lie in the booking window (BR-03). Stay rules (BR-17) are taken per room type: the rule covering the arrival date decides min/max nights, closed to arrival and min/max advance days (counted from today, company time); the rule covering the departure date decides closed to departure. Room types whose rules fail are left out; when every candidate room type is ruled out → 422 `stay_rule_violation` with `violations: [{room_type, rule}]`. `none_reason` as for `/v1/availability` |
| `POST /v1/holds`, `DELETE /v1/holds/{id}` | Create / release a hold. DELETE → 204, the hold becomes `expired` and its slot is free (capacity-freed hook runs); releasing an expired hold again is a no-op; a hold that became an appointment → 409 `invalid_transition`. POST `{service_id, resource_id, start, party_size?, client: {phone?, email?, name?}}` (interval services only, else 422 `invalid_request`); the client is found by phone, else email, else created (Flow A 1) → 201 `{id, status, service_id, resource_id, client_id, start, end, hold_expires_at, time_zone}`. `start` must be a free slot of that resource as `GET /v1/availability` computes it (after releasing expired holds); a taken or non-existent slot → 409 `slot_taken` with `alternatives` (same shape as availability slots: up to `slots_shown` slots of the service for the party size on any of its resources, nearest to the requested start first, then earlier, then by resource name). 422 `booking_window`, `client_restricted` |
| `POST /v1/appointments` | `{hold_id, booking_data, preferred_channel?, consents?}` → 201 booked appointment (fee snapshot, reference code); `preferred_channel` (`whatsapp`, `sms`, `email`) is stored on the client; `consents` (unique channels of `whatsapp`, `sms`, `email`) are appended to `client_consents` with source `api` (BR-12). The commit also schedules reminders (BR-09) and queues `booking_confirmed`. 404 for unknown or client-less holds; 409 `hold_expired` (hold past its expiry or released), `slot_taken`, `invalid_transition` (not `held`); 422, checked in this order: `missing_fields` (with `missing_fields: [key]`: required keys absent, null or blank), `booking_window`, `client_restricted`, `client_limit` |
| `GET /v1/appointments/{id}`, `GET /v1/appointments/by-reference/{code}` | Read (client token or staff) |
| `POST /v1/appointments/{id}/confirm` | Confirm attendance (`booked` → `confirmed`; not staff-only principals) |
| `POST /v1/appointments/{id}/cancel` | Cancel (also staff); 422 `past_cutoff` for clients, with an inbox item `past_cutoff` for staff; pending reminders become `cancelled`; capacity-freed hook runs |
| `POST /v1/appointments/{id}/reschedule` | `{hold_id}` (a live hold of the same client and service, else 422 `invalid_request`; expired → 409 `hold_expired`) → 200 new appointment (also staff); clients are held to the cutoff like cancel; BR-08 does not apply; the new appointment keeps the old booking data |
| `POST /v1/waitlist-entries`, `GET/DELETE /v1/waitlist-entries/{id}` | Join, read, leave. POST `{service_id, resource_id?, from, to, preferred_times?, party_size?, booking_data?, client: {phone?, email?, name?}, preferred_channel?, consents?}` → 201 `{id, status, service_id, resource_id, client_id, from, to, preferred_times, party_size, booking_data, joined_at, expires_at, fulfilled_appointment_id, time_zone}`: the client is found or created as for holds (no client token); `preferred_channel` and `consents` as for `POST /v1/appointments`; `from` < `to`, `to` in the future; interval services only (else 422 `invalid_request`); a `resource_id` must deliver the service (422 `invalid_request`); then 422 `outside_schedule` (no slot of the schedule, free or taken, starts in `[from, to)` within the booking window at a preferred time, for the resource if given and the party size; a range that is only partly open is kept whole), `missing_fields`, `client_restricted`, `waitlist_limit` (`waiting` + `offered` entries ≥ `max_waitlist_per_client`), in that order; `expires_at` = `to`; queues `waitlist_joined`. `preferred_times`: `[{weekdays?: [1–7], start: "HH:MM", end: "HH:MM"}]`, company wall time `[start, end)`, `end` may be `24:00`, empty = any time. GET/DELETE: the client's token or the `staff` scope (as for appointments). DELETE → 204, `withdrawn` (again: no-op; `fulfilled`/`expired` → 409 `invalid_transition`); an open offer of the entry becomes `declined` and the slot goes to the next entries |
| `POST /v1/waitlist-offers/{id}/accept`, `/decline` | No client token (the offer id is an unguessable UUID sent only to the client, like a hold id); the audit actor is the offer's client. Accept → 200 `booked` appointment, as a commit (fee snapshot, reminders, `booking_confirmed`, `appointment.booked`) with the entry's booking data and party size, plus `waitlist.offer_accepted`; the commit's 422 checks apply (`missing_fields`, `booking_window`, `client_restricted`, `client_limit`). Decline → 200 `{id, entry_id, status, resource_id, start, end, offered_at, expires_at, responded_at, time_zone}`; declining twice is a no-op. Both: 409 `offer_taken` (`taken`, or without a waitlist hold the slot is no longer free), `offer_expired` (`expired`, or open past `expires_at`), `invalid_transition` (already accepted or declined); unknown → 404 |
| `POST /v1/client-verifications`, `POST /v1/client-verifications/{id}/check` | OTP; same response whether or not the client exists. POST `{channel: sms|whatsapp|email, phone? (sms, whatsapp), email? (email)}` → 201 `{id, expires_at}`; the code goes only to a known client with that contact, on that channel (WhatsApp template `verification_code`); a failed send does not change the answer. Check `{code}` → 200 `{client_token, client_id, expires_at}`; 422 `code_invalid` (wrong code, counted; unknown id; already used; locked after 5 wrong attempts, even for the right code) or `code_expired` |

**Staff** (`staff`)

| Method & path | Purpose |
| --- | --- |
| `GET /v1/agenda?date=&resource_id=` | Day agenda by resource → `{date, time_zone, resources: [{resource_id, resource_name, appointments: [{id, reference_code, status, start, end, service_id, service_name, client_id, client_name, party_size, payment_status}]}]}`. `date` is a company-local day (default today); appointments starting that day in `booked`, `confirmed`, `completed`, `no_show`, by start; resources by name, only those with appointments |
| `GET /v1/appointments` | Search: `from`, `to` (bound the start, `[from, to)`), `status` (repeatable), `resource_id`, `client_id`, `outcome_missing` (`true`: `booked`/`confirmed` whose start has passed) → paginated appointments by start |
| `POST /v1/appointments/{id}/outcome` | `{outcome: completed|no_show}`, `If-Match`; only `booked`/`confirmed` at or after the start: earlier → 422 `not_yet_started`; `completed`/`no_show` → 422 `already_marked`; other states → 409 `invalid_transition`. Records `outcome_marked_at`/`_by`; emits `appointment.completed` / `appointment.no_show` |
| `PUT /v1/appointments/{id}/payment` | `{status, paid?: {amount, currency}, reference?}`, `If-Match`: `partly_paid` and `paid` need `paid`, `unpaid` takes none (and clears it); `paid.currency` must equal the fee snapshot's currency when there is a fee (422 `invalid_request`); `held`/`expired` → 409 `invalid_transition`. The appointment's `version` increases |
| `GET /v1/appointments/{id}/events` | Audit trail, oldest first, paginated (also admin) |
| `GET /v1/clients`, `GET /v1/clients/{id}` | Search by `phone` (exact), `email` (exact, case-insensitive), `name` (substring), `restricted` (`limit_active`/`block` in force or not), by creation time; client with `no_show_count`, `restriction: {action: warn|limit_active|block, limit, until} | null` and `restriction_cleared_at`, under the company's default no-show policy |
| `DELETE /v1/clients/{id}/restriction` | Clear restriction (every mark recorded so far stops counting); `excuse` (repeatable) reclassifies this client's no-shows as excused (other ids → 422 `invalid_request`); → 200 client |
| `GET /v1/inbox-items`, `POST /v1/inbox-items/{id}/close` | Staff inbox: list newest first (filters `status`, `kind`); close `{note?}` records who closed it; closing a closed item → 409 `invalid_transition` |

**Inbound** (provider-authenticated, no API key)

| Method & path | Purpose |
| --- | --- |
| `POST /v1/inbound/twilio/messages` | WhatsApp/SMS from clients; verify `X-Twilio-Signature`; route to open session, pending reminder/offer, or new session (Phase 5: reminder threads; sessions and offer replies from Phase 8: in Phase 7 offers are answered through the API) |

Inbound conversations (Phase 8): in order, (1) a button payload answers its reminder (`<choice>:<reference_code>`) or waitlist offer (`accept|decline:<offer_id>`); (2) an open session of that phone on that channel continues (an idle one expires and the message goes on; while the session answers an earlier message, `session_busy`, the message is dropped with an ids-only log and nothing is sent); (3) a reminder thread takes the reply (Flow B, as in Phase 5); (4) a clear accept (`1`, `da`, `yes`, `accept`) or decline (`2`, `nu`, `no`, `decline`, `refuz`) answers the phone's latest open waitlist offer (accept books as `POST /v1/waitlist-offers/{id}/accept`; a closed offer → "no longer available", a refused booking → its reason; decline → "you stay on the waitlist"); (5) anything else starts a session (`verified`, BR-07) in the company where the phone is a known client with the latest activity (`coalesce(last_activity_at, created_at)`); unknown phones are ignored (ids-only log). Lookups use `inbound_open_session(phone, channel)`, `inbound_open_offers(phone)` and `inbound_client_company(phone)` (migration `0014`, `SECURITY DEFINER`, `EXECUTE` for `app_api`; suspended companies excluded). Conversation replies go back on the client's channel as one message: the turn's texts, then the quick replies numbered (`1. …`; slots under a line with their resource name, once per resource), and in WhatsApp/SMS sessions a number answer picks that quick reply. The default SMS/WhatsApp `waitlist_offer` text ends with "Reply 1 to accept, 2 to decline." |
| `POST /v1/inbound/twilio/status` | Delivery status; failures trigger fallback |
| `POST /v1/inbound/brevo/events` | Email delivered/bounced; verified by secret token |

Inbound details (Phase 5): Twilio requests are verified with `TWILIO_AUTH_TOKEN` over `PUBLIC_BASE_URL` + path (+ query) and the form parameters (Twilio's algorithm); Brevo events must carry `Authorization: Bearer <BREVO_WEBHOOK_TOKEN>`. A missing or wrong proof, or an unset secret, is 403 `unauthorized`; accepted callbacks answer 204 without a body (Twilio sends no reply message). Brevo `delivered`, `opened`, `unique_opened`, `click` count as delivered; `soft_bounce`, `hard_bounce`, `blocked`, `invalid_email`, `error` as failed; other events are ignored. Statuses are mapped to their company through `inbound_notification_company(provider_message_id)`. Replies are matched through `inbound_reply_threads(phone, since)` (migration `0009`, `SECURITY DEFINER`, `EXECUTE` for `app_api`): appointments still `booked`/`confirmed` that started at most 1 day ago and whose `reminder` was sent to that phone by WhatsApp or SMS. The company of the latest such reminder wins; a reference code in the button payload or text picks the appointment, else exactly one thread must remain, else the client gets `which_appointment`. The reply is handled in that company's tenant context with the client as actor.

**Outgoing webhooks** — events `appointment.booked|confirmed|cancelled|rescheduled|auto_cancelled|completed|no_show`, `inbox_item.created`, `waitlist.offer_sent|offer_accepted|offer_expired`. Body `{id, type, created_at, company_id, data}`. Headers `X-Webhook-Id`, `X-Webhook-Timestamp`, `X-Webhook-Signature: sha256=<hex HMAC-SHA256(secret, timestamp + "." + body)>`. Retries with exponential backoff (1 min doubling, 8 attempts), then status `dead`. Phase 5: a delivery row is queued per active endpoint subscribed to the type, in the transaction of the event; `X-Webhook-Timestamp` is Unix seconds; the body is compact JSON with sorted keys; only a 2xx answer delivers (any other status, a timeout of 10 s or no connection is a failed attempt, recorded as `HTTP <status>` or `network error`); after the n-th failure the next attempt is 2^(n-1) minutes later; the 8th failure is `dead`. Deliveries reach public addresses only (SSRF): the worker resolves the endpoint's host itself and connects, to the address it checked, only when every resolved address is global (not loopback, private, link-local, shared, multicast or unspecified, IPv4-mapped included); otherwise the attempt fails as `network error`. Webhooks use their own HTTP client, without idle connections. Deliveries of suspended companies and inactive endpoints wait. Appointment events carry `{id, reference_code, status, service_id, resource_id, client_id, start, end, time_zone, cancel_reason, rescheduled_from_id, version}` (times in the company zone); `inbox_item.created` carries `{id, kind, summary, client_id, appointment_id}`; `waitlist.*` events carry the offer `{id, entry_id, client_id, service_id, resource_id, start, end, time_zone, status, expires_at}` (`offer_sent` per offer, `offer_accepted` on accept, `offer_expired` on timeout only). A reschedule emits `appointment.rescheduled` for the new appointment only.

### 10.3 Error codes

`invalid_request`, `unauthorized`, `insufficient_scope`, `not_found`, `invalid_transition`, `version_mismatch`, `idempotency_mismatch`, `slot_taken`, `hold_expired`, `booking_window`, `client_limit`, `client_restricted`, `missing_fields`, `past_cutoff`, `offer_taken`, `offer_expired`, `waitlist_limit`, `outside_schedule` (422: a waitlist range without a scheduled time), `schedule_overlap`, `location_conflict`, `stay_rule_violation`, `code_invalid`, `code_expired`, `not_yet_started`, `already_marked`, `session_closed`, `session_busy` (409: another message of the session is still being answered), `rate_limited`, `token_expired`, `key_expired`, `user_token_required`, `company_suspended`, `no_company`, `last_admin`, `origin_not_allowed`, `already_exists` (409: a unique name such as a company slug or a user's email is taken), `in_use` (409: still referenced, e.g. a location), `stay_rule_overlap` (409), `internal_error` (any unexpected server failure; 500, no internal details in the body).

### 10.4 Authentication and authorization

**Identity provider setup (Keycloak 26+).** Two realms, so platform operators and customer users never share a user pool:

| Realm | Users | Clients | Notes |
| --- | --- | --- | --- |
| `platform` | Platform super admins | `platform-console` (public, Authorization Code + PKCE S256), `appointments-cli` (Device Authorization Grant) | MFA required action for every user; no self-registration |
| `customers` | Company users | `admin-console` (public, Authorization Code + PKCE S256; also used by Swagger UI at `/docs`), `appointments-cli` (Device Authorization Grant) | Organizations enabled, one organization per company; `organization` client scope always requested; roles `company_admin`, `staff`; MFA required for `company_admin`; no self-registration |

Both realms: an audience mapper adds `appointments-api` to `aud`; access token lifespan 300 s; refresh token rotation on with reuse revoking the session; SSO session idle 30 min, max 10 h; offline tokens disabled; implicit flow and direct access (password) grants disabled; brute-force detection on; Keycloak sends emails through Brevo SMTP. Realm exports live in `deploy/keycloak/` and are linted by tests (T-P2-44).

**Access token validation** (every request with a JWT; any failure → 401 `unauthorized`, or `token_expired`):

1. Parse the header without trusting it. `alg` must be in the configured allowlist (`RS256`, `ES256`); reject `none` and every `HS*`.
2. Verify the signature with the key whose `kid` matches, from the issuer's JWKS (`<issuer>/protocol/openid-connect/certs`); the key's algorithm must equal the header `alg`. Cache JWKS for 10 min; on an unknown `kid`, refetch at most once per minute. If the IdP is unreachable, cached keys stay in use.
3. `iss` equals one of the two configured issuers exactly; it decides the principal type (platform or company user).
4. `aud` contains `appointments-api`; `azp` is one of the realm's allowed clients (`OIDC_PLATFORM_CLIENTS`, `OIDC_CUSTOMERS_CLIENTS`; defaults are the realm's public clients of the table above).
5. `exp`, `nbf`, `iat` checked with at most 60 s leeway.
6. Token kind: the payload `typ` must be `Bearer` (Keycloak access token); ID tokens and refresh tokens are refused.
7. Required claims: `sub`; for the `customers` realm exactly one entry in `organization`, mapped to a company through `companies.idp_organization_id` (none, several, or unknown → 403 `no_company`). The realm's organization mapper has *add organization id* on, so the claim is `{"<alias>": {"id": "<organization id>"}}`; the alias-only list form carries no id and is refused.
8. Roles from `realm_access.roles`: `platform_admin` → scope `platform`; `company_admin` → `admin`, `staff`, `booking`, `conversation`; `staff` → `staff`.
9. Status check (cached at most 60 s): company `active` (else 403 `company_suspended`) and company user not disabled (else 401). A subject with no `company_users` row in that company → 401 (deny by default). The first valid token of an invited user marks them `active` and records `last_seen_at` (refreshed at most once per cache period). API keys are looked up on every request, so a suspended company's keys are refused at once.

**API keys:**

- Format: `apk_live_<key_id>_<secret><checksum>` for secret keys, `apk_pub_<key_id>_<secret><checksum>` for publishable keys. `key_id` is 12 base62 characters (stored in clear, used for lookup); `secret` is 30 base62 characters (≈ 178 bits); `checksum` is 6 base62 characters of CRC32 over the rest, so malformed keys are rejected before any database lookup and leaked keys are recognisable by secret scanners.
- Storage: only `key_id`, SHA-256 of the full key, scopes, kind, `allowed_origins`, `expires_at`, `revoked_at`, `last_used_at` (updated at most once a minute), creator. Compare hashes in constant time.
- Never accepted in a URL or query string. Rate limits per key; publishable keys get stricter limits and must send an `Origin` header listed in `allowed_origins` (else 403 `origin_not_allowed`).
- Expired → 401 `key_expired`; revoked → 401 `unauthorized`; both write a security event (`api_key_expired_used`, `api_key_revoked_used`). Origins compare case-insensitively.

**Authorization rules:**

- Each route declares its scopes and, where BR-23 requires it, `user_token_required`. Checks happen in a FastAPI dependency before the handler runs.
- Company principals can never reach `/v1/platform/*`; platform principals can reach nothing else except `/v1/me`.
- Any company id in a path or body must equal the principal's company, otherwise 404 (do not reveal that it exists).
- Staff users and staff-scoped keys can do everything in the Staff API; only `admin` can change configuration.

**References:** RFC 9700 (OAuth 2.0 Security Best Current Practice), RFC 7636 (PKCE), RFC 8628 (Device Authorization Grant), RFC 9068 (JWT access tokens), RFC 8725 (JWT Best Current Practices), Keycloak Server Administration Guide — Organizations, GitHub token format (prefix + checksum).

---

## 11. Database design

### 11.1 Conventions

PostgreSQL 16, extensions `btree_gist`, `citext`. UUID primary keys (`gen_random_uuid()`), `timestamptz` everywhere, half-open `tstzrange` `[start, end)` for booked periods, `int4range` of minutes since midnight for schedule blocks, `daterange` for validity. Every tenant table has `company_id` and row-level security. Enums as PostgreSQL enum types. Money as `numeric(12,2)` + `char(3)` currency.

### 11.2 Tables (key columns)

| Table | Key columns |
| --- | --- |
| `companies` | `name`, `slug` unique, `time_zone`, `default_language`, `supported_languages[]`, `pivot_languages[]`, policy columns of section 7, `no_show_policy` / `waitlist_policy` / `retention_policy` jsonb, `inbox_email`, `staff_whatsapp_e164`, `status` (`active`/`suspended`), `suspended_at`, `suspended_reason`, `idp_organization_id` unique, `retention_run_on` (company-local day of the last retention run, migration `0015`) |
| `company_users` | `company_id`, `idp_subject` unique, `email` citext, `display_name`, `roles[]` ⊆ {`company_admin`, `staff`}, `status` (`invited`/`active`/`disabled`), `invited_at`, `last_seen_at` |
| `security_events` | `company_id` nullable, `actor_type` (`platform_admin`, `company_user`, `api_key`, `system`), `actor_id`, `event_type`, `outcome`, `source_ip`, `detail` jsonb, `created_at` |
| `api_keys` | `company_id`, `name`, `kind` (`secret`/`publishable`), `key_id` unique, `key_hash` unique, `scopes[]` ⊆ {`admin`,`staff`,`booking`,`conversation`} (publishable: only `conversation`), `allowed_origins[]`, `expires_at` not null, `revoked_at`, `last_used_at`, `created_by` → `company_users`, `rotated_from_id` |
| `webhook_endpoints` | `url` (https), `secret_ciphertext`, `event_types[]`, `active` |
| `webhook_deliveries` | `endpoint_id`, `event_id`, `event_type`, `payload`, `status`, `attempts`, `next_attempt_at`, unique (`endpoint_id`, `event_id`) |
| `model_registry` | `company_id` nullable (global), `node`, `provider`, `model`, `base_url`, `temperature`, `max_tokens`, `timeout_ms`, `fallback_model`, `escalation_model`; unique (company or global, node) |
| `service_categories` | `name`, `sort_order` |
| `services` | `category_id`, `name`, `slot_type` (`interval`/`night_range`), `duration_minutes`, `buffer_minutes`, `check_in_time`, `check_out_time`, `fee_amount`, `fee_currency`, `fee_kind`, `required_fields` jsonb, `sensitive`, `active`, nullable policy overrides |
| `locations` | `name`, `address` |
| `resources` | `kind`, `name`, `capacity`, `seats`, `room_type`, `default_location_id`, `active` |
| `service_resources` | (`service_id`, `resource_id`) |
| `schedule_blocks` | `resource_id`, `weekday` 1–7, `minutes` int4range, `valid` daterange, `location_id` |
| `schedule_exceptions` | `resource_id` nullable (whole company), `kind` (`closed`/`extra_open`), `period`, `reason` |
| `stay_rules` | `room_type`, `dates` daterange, `min_nights`, `max_nights`, `closed_to_arrival`, `closed_to_departure`, `min_advance_days`, `max_advance_days` |
| `clients` | `phone_e164`, `email` citext, `name`, `language`, `preferred_channel`, `restriction` jsonb (from Phase 6 only a staff clearing `{cleared_at}`; the restriction itself is computed, Phase 6), `restricted_until` (unused from Phase 6), `last_activity_at`; unique per company on phone and on email; check phone or email present |
| `client_consents` | `client_id`, `channel`, `granted`, `source`, `recorded_at` (append-only; latest wins) |
| `client_verifications` | `client_id`, `channel`, `code_hash`, `attempts`, `expires_at`, `verified_at` |
| `client_tokens` | `client_id`, `verification_id`, `token_hash` unique (SHA-256 of the token), `expires_at` (migration `0007`; `app_api` may `SELECT, INSERT, DELETE`) |
| `client_erasures` | `client_id` (no reference: the client is gone), `erased_at`, `actor_type`, `actor_id`, `result` jsonb; unique (`company_id`, `client_id`) (migration `0015`; `app_api` may `SELECT, INSERT`) |
| `appointments` | `reference_code` (unique per company), `client_id` (null only for waitlist-offer holds), `service_id`, `resource_id`, `period`, `party_size`, `status`, `hold_purpose`, `hold_expires_at`, `exclusive`, `booking_data`, fee snapshot, `payment_status`, `paid_amount`, `paid_currency` (with `paid_amount`), `payment_reference`, `booked_at`, `confirmed_at`, `cancelled_at`, `cancel_reason`, `outcome_marked_at`, `outcome_marked_by_type`, `outcome_marked_by_id`, `outcome_excused_at` (a reclassified `no_show`; migration `0010` adds it with `paid_currency` and `payment_reference`), `rescheduled_from_id`, `created_via`, `session_id`, `version`, `anonymised_at` (retention or erasure removed the client link and booking data, migration `0015`) |
| `appointment_events` | audit: `appointment_id`, `from_status`, `to_status`, `actor_type` (`client`, `company_user`, `api_key`, `system`), `actor_id`, `channel`, `detail`, `created_at` |
| `reminders` | `appointment_id`, `offset_minutes`, `send_at`, `status`, `sent_at`; unique (`appointment_id`, `offset_minutes`) |
| `waitlist_entries` | `client_id`, `service_id`, `resource_id`, `wanted` tstzrange, `preferred_times` (10.2 format), `party_size`, `booking_data`, `status`, `joined_at`, `expires_at` (= end of `wanted`), `fulfilled_appointment_id` |
| `waitlist_offers` | `entry_id`, `hold_id` → appointments (null when `waitlist_first` is off, migration `0011`), `resource_id`, `period` (the offered slot, migration `0011`), `status`, `offered_at`, `expires_at`, `responded_at` |
| `sessions` | `client_id`, `channel`, `language`, `status`, `graph_thread_id` unique, `turns`, `turn_started_at` (the turn in progress, migration `0019`), timestamps |
| `messages` | `session_id`, `role`, `content`, `external_id`, `created_at`, `seq` (identity; write order within one clock reading, migration `0012`) |
| `langgraph.*` | LangGraph checkpoint tables `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations` (migration `0013`; schema `langgraph`; no `company_id`: a `graph_thread_id` is reached only through its RLS-guarded session; `app_api` and `app_jobs` read/write, other roles nothing) |
| `faq_entries` | `question`, `answer`, `language` |
| `message_templates` | `key`, `channel`, `language`, `subject`, `body`, `whatsapp_template_name`, `approved`; unique (company, key, channel, language) |
| `idempotency_keys` | `company_id`, `key` uuid, `method`, `path`, `request_hash` (SHA-256 of the canonical JSON body), `response_status`, `response_body` jsonb, `created_at` (from the injected clock); unique (`company_id`, `key`) |
| `notifications` | `client_id`, `appointment_id`, `waitlist_offer_id`, `template_key`, `channel`, `language`, `recipient`, `status`, `provider_message_id` (unique when set), `error`, outbox columns `variables` jsonb, `fallback` jsonb, `sensitive`, `send_after` (migration `0008`), `unclear_replies` (migration `0009`), timestamps |
| `inbox_items` | `kind` (`handoff`, `unconfirmed`, `unclear_reply`, `past_cutoff`, `not_understood`), `status`, `client_id`, `appointment_id`, `session_id`, `summary`, `closed_at`, `closed_by_type`, `closed_by_id`, `close_note` |

**Enum values** not fixed elsewhere in this spec (decided in Phase 1):

| Column | Values |
| --- | --- |
| `resources.kind` | `person`, `asset` |
| `fee_kind` (services, appointment fee snapshot) | `price`, `deposit`, `no_show_fee` |
| `appointments.hold_purpose` | `client`, `waitlist_offer` |
| `appointments.cancel_reason` | `client_request`, `staff_request`, `auto_deadline`, `rescheduled` |
| `appointments.created_via`, all channel columns | `whatsapp`, `sms`, `email`, `chat`, `api` |
| `outcome_marked_by_type`, `inbox_items.closed_by_type` | `company_user`, `api_key` |
| `reminders.status` | `pending`, `sent`, `skipped`, `cancelled`, `failed` |
| `notifications.status` | `queued`, `sent`, `delivered`, `failed`, `skipped` |
| `webhook_deliveries.status` | `pending`, `delivered`, `retrying`, `dead` |
| `sessions.status` | `open`, `closed`, `handed_off`, `expired` |
| `inbox_items.status` | `open`, `closed` |
| `messages.role` | `client`, `assistant`, `staff`, `system` |
| `security_events.outcome` | `success`, `failure` (`event_type` is free text) |
| `model_registry.provider` | `anthropic`, `bedrock`, `vertex`, `openai_compatible`, `ollama` |

Defaults of the company jsonb policies follow section 7: `no_show_policy` `{counts_late_cancellation, window_months, actions[{count, action: warn|limit_active|block, limit?}], prepaid_exempt, restricted_client_instructions?}`; `waitlist_policy` `{offer_mode, batch_size, priority, offer_window_near_minutes, offer_window_far_minutes, near_threshold_hours, max_offers_per_entry_per_day, waitlist_first}`; `retention_policy` `{messages_days, appointments_months, waitlist_days, notifications_days, audit_months, security_events_months, inactive_clients_months}`. Services carry the same columns as nullable overrides for every field marked *(service)*.

References between tenant tables are composite foreign keys `(company_id, x_id) → x(company_id, id)`, so no row can point into another company, even for `app_jobs`.

### 11.3 Integrity rules the database must enforce

```sql
-- capacity-1 resources: no overlapping active appointments
EXCLUDE USING gist (resource_id WITH =, period WITH &&)
  WHERE (exclusive AND status IN ('held','booked','confirmed'));

-- capacity-N resources: BEFORE INSERT/UPDATE trigger that
--   SELECT capacity FROM resources WHERE id = NEW.resource_id FOR UPDATE;
--   sets NEW.exclusive := (capacity = 1);
--   counts overlapping active appointments; raises exclusion_violation if count >= capacity.

-- schedule blocks: no overlap per resource, and no two resources in one location at once
EXCLUDE USING gist (resource_id WITH =, weekday WITH =, minutes WITH &&, valid WITH &&);
EXCLUDE USING gist (location_id WITH =, weekday WITH =, minutes WITH &&, valid WITH &&)
  WHERE (location_id IS NOT NULL);

-- stay rules: no overlapping date ranges per room type
EXCLUDE USING gist (company_id WITH =, room_type WITH =, dates WITH &&);
```

Also: check constraints (held ⇒ `hold_expires_at` and `hold_purpose` set; client null only for waitlist-offer holds, in status `held` or `expired` (a released offer hold expires without a client), or for anonymised appointments (`anonymised_at` set, SPEC 14); cancelled ⇒ `cancel_reason`; interval services ⇒ `duration_minutes`; night-range ⇒ check-in/out times; fee amount, currency and kind all or none); an AFTER trigger writing `appointment_events` on insert and status change, reading actor from `app.actor_type`, `app.actor_id`, `app.channel` settings (unset actor → `system`; `created_at` from `clock_timestamp()`; `SECURITY DEFINER`, so API roles cannot insert audit rows themselves); a function `expire_holds(resource_id, now DEFAULT now())` used before booking, returning the number of holds released (`resource_id` NULL → every hold visible to the caller; `now` lets callers pass the injected `Clock`). Map `exclusion_violation` to API 409 `slot_taken`.

### 11.4 Row-level security

Enable RLS on every tenant table with policy `company_id = current_setting('app.company_id', true)::uuid` (USING and WITH CHECK). `companies` filters on `id`. `model_registry` allows reading global rows (`company_id IS NULL`). The API connects as `app_api` (no BYPASSRLS); the worker uses `app_jobs` (BYPASSRLS) and sets `app.company_id` per job anyway. Platform routes use `app_platform`, which has privileges only on `companies`, `company_users` and `security_events` and none on tenant business tables. `security_events` RLS lets a company read rows with its own `company_id`. Tests must prove cross-tenant reads return nothing and writes are refused.

Policies read `NULLIF(current_setting('app.company_id', true), '')::uuid`, so a transaction without tenant context sees no rows. `app_platform` has a `USING (true)` policy on its three tables (it works across companies). `app_api` may only `SELECT, UPDATE` its own `companies` row, only `SELECT` `appointment_events`, and only `SELECT, INSERT` `client_consents` (append-only). Roles are created by migration `0002` as `NOLOGIN`; provisioning grants `LOGIN` and passwords. Downgrading revokes privileges but keeps the cluster-wide roles.

**Inbound lookups** (migration `0009`): `inbound_reply_threads` and `inbound_notification_company` (section 10.2 Inbound) follow the same rules as the auth lookups below.

**Auth lookups before tenant context** (migration `0005`). The company is only known after the credential is resolved, but RLS hides every tenant row until `app.company_id` is set. Three `SECURITY DEFINER` functions (fixed `search_path`, `EXECUTE` granted only to `app_api`) answer exactly what authentication needs: `auth_company_by_organization(org_id)` → company id and status; `auth_company_user(company_id, idp_subject, seen_at)` → user id, status, roles, marking an invited user `active` and recording `last_seen_at` (disabled users are untouched); `auth_api_key(key_id)` → the key record and its company's status.

---

## 12. Conversation graph and model layer

### 12.1 Graph

```
inbound message
  → detect_language (code; small model only for very short text)
  → understand_message (small model, structured output)
  → resolve_and_match (code: dateparser in company TZ, rapidfuzz/embeddings on service & resource names; small model if still ambiguous)
  → route_by_intent
       book / cancel / reschedule → booking_actions (code, calls services)
       question                  → answer_question (small model + FAQ retrieval)
       reminder_reply            → classify_reply (buttons/keywords in code; small model for free text)
  → write_reply (template when fixed; small model otherwise; in client language)
  → send
understand_message invalid twice, mixed intents, complaint → escalate (mid model)
escalate fails → handoff_summary (small model) → inbox item + client told staff will follow up
```

State is checkpointed per session (`graph_thread_id`) with the Postgres checkpointer. Each node is a plain function `(state, deps) -> state_update`, unit-tested with fakes.

Phase 8 decisions:
- One graph run per client turn, one turn per session at a time. The session service (1) locks the open session, marks the turn running (`turn_started_at`), counts it and records the client's message, (2) runs the graph, whose nodes open their own short tenant transactions (no transaction is open during a model call), (3) records the replies and the session status and ends the turn. A start runs its greeting (and first message) as the session's first turn. A turn that fails is ended before the error is answered; a mark left by a crashed process stops counting 2 minutes (`TURN_LEASE`) after the turn started. A message while a turn runs → 409 `session_busy`. A greeting, a quick reply or the answer to a booking-field question goes straight to `booking_actions` (no model); free text goes through `understand_message`.
- `resolve_and_match`: the date phrase is read by `dateparser` (Romanian and English, future dates, numeric dates day first: `12/03`, `12.03`, `12-03` are 12 March, relative to now in the company zone; today's date written as a date, e.g. `16 December` on 16 December, is today, not next year) after part-of-day words and a clock time (`10:30`, `10h30`, `la 9.15`, `la 10 și 30`, `hour 16 and 30 minutes`, `2:30 pm`, `la 14`, but not `la 5 martie`) are taken out; the range is that local day, or its part (morning 00:00–12:00, afternoon 12:00–17:00, evening 17:00–24:00); a part of day alone means today; an unreadable phrase gives no range (the booking window). A clock time (the model's `time`, else the one in the phrase) makes the range the whole day and sets the wanted start; an hour below 12 with `afternoon`/`evening` is read in the afternoon (`seara la 7` = 19:00); a time without a day falls, while slots are listed, on the first listed day with a slot at that time, else the first listed day ("la ora 11:30" after the A1 nearest times is checked on their day); otherwise on the day already being discussed, else today. A message with only a time and intent `other` is understood (the time is an extracted fact). Services and resources are matched word by word on accent-free names (`rapidfuzz` ratio ≥ 75, or a prefix of ≥ 4 letters); names within 10 % of the best score are listed for the client to pick; no match at all asks `match_service_fallback` to pick a number from the service list or none. Booking fields from the message are kept only for the service's non-sensitive keys.
- `booking_actions` asks, in order: service (most booked services first in the greeting), missing required fields one at a time (the answer is the value; never sent to a model), resource when more than one delivers the service (or `any`), then up to `slots_shown` slots in the wanted range. A wanted start (a typed time) that is a free slot is held at once, as if the client had picked it (summary with *confirm* / *change*); not free → the A1 nearest slots to that time. The wanted start is used once (`change` lists the slots again). Every list of slots (wanted range, A1, A2) says that another day can be typed (handled as any free-text date), and, when a later day has a free slot, ends with the quick reply *next free day* (`day:YYYY-MM-DD`): the first local day after the last listed slot's day with a free slot (same resource and party size); picking it makes that day the wanted range and lists its slots as above. A1: none there → the `slots_shown` slots nearest to the wanted start in the booking window, in time order, plus *join the waitlist* / *no*, introduced by one text that offers both (quick replies follow the turn's last text); nothing at all → only the waitlist. The waitlist is offered only when the wanted time is scheduled but taken: a typed wanted start must be a slot of the schedule, else the wanted range (else the booking window) must contain one (Flow D: free or taken, same resource and party size). Otherwise (a closed day, after hours, outside the booking window) the nearest slots come with a text saying there are no appointment times then and no waitlist; with nothing free at all, only the "no free times" text. The waitlist entry covers the wanted range (else the booking window). While *join the waitlist* / *no* are offered, a typed answer with `reply_choice` `join_waitlist` or `decline` (e.g. "o să aștept", "no thanks") acts as that quick reply; offered nothing of the kind, it is handled as any other message. A2: `slot_taken`, `hold_expired` or `booking_window` at hold or commit → apology and the slots nearest to the lost one. Other refusals (`client_limit`, `client_restricted`) are explained. `change` at the summary releases the hold (A9). A message naming a service the company does not offer, or with intent `other` and nothing extracted, counts as unrecognised. An unrecognised turn is answered with an apology and the pending question again, with the same options (slots, waitlist, summary, resource or existing-appointment choice; a hold stays); only when no specific question is pending (greeting, *anything else?*, service choice) are the services listed.
- `answer_question` (A4): the model only returns the number of the FAQ entry (session language, else all; numbered in question order) that answers the question, or null; the reply is that entry's stored answer, else a fixed "no answer" text; then the pending question is repeated. Without FAQ entries no model is called.
- `write_reply` renders fixed texts (built in for `en` and `ro`) in the session language.
- Languages (BR-13): a language given at start stays. Otherwise `detect_language` runs on every free-text turn: lingua; below 0.5 confidence, text of fewer than 3 words goes to `detect_language_fallback`, longer text keeps the current language; a language outside a non-empty `supported_languages` becomes `default_language`. The session and client store it. A language in `pivot_languages`: `translate_pivot` turns the client's text into English before `understand_message`, and the rendered English replies (and quick-reply labels other than service, resource and slot names) into the language after. A language without built-in texts and not pivot: the `write_reply` model writes the English replies in it. A failed or incomplete translation leaves the text unchanged (client text in, English out).
- A5: three unrecognised turns in a session (`not_understood`), or a failed escalation (`handoff`), go to `handoff_summary`: the model summarises the masked transcript for staff in two sentences (a fixed summary when it cannot); an inbox item of that kind with the session is created (staff alert, `inbox_item.created`), the session's holds are released, the client is told staff will contact them, and the session ends `handed_off`. The turn that brings `turns` to `max_turns_per_session` is answered by a handoff (kind `handoff`) instead (T-P8-15).
- A6: the worker job `sessions` (first in each pass after offer timeouts) expires each open session whose `last_activity_at` is `session_idle_minutes` old (`expired`, `ended_at`), releasing its holds.
- A7: once a service is known, a verified client with a `booked`/`confirmed` appointment of it not yet over is shown the next one with *keep* (session `closed`), *reschedule* (Flow C: cutoff checked first, past it → `past_cutoff` text and inbox item; slots on the same resource; the confirm reschedules in one transaction, keeping the booking data) or *book another* (asked once per service; BR-08 applies at commit).
- Model inputs (T-P8-14): every node gets its models through a wrapper that masks the session's `sensitive` booking values and every 6-digit number in both prompts; answers to booking-field questions never reach a model; transcripts store them as `[sensitive]`.
- Checkpoints: `AsyncPostgresSaver` on a psycopg pool with `DATABASE_URL` and `search_path=langgraph`; tests use the in-memory saver except T-P8-16. Phase 9 retention deletes a session's checkpoints with its messages.

### 12.2 Structured output of `understand_message`

```json
{
  "intent": "book | cancel | reschedule | question | reminder_reply | other",
  "service_text": "string | null",
  "resource_text": "string | null",
  "date_phrase": "string | null",
  "part_of_day": "morning | afternoon | evening | null",
  "time": "HH:MM (24 h) | null",
  "party_size": "int | null",
  "booking_fields": { "key": "value" },
  "reference_code": "string | null",
  "reply_choice": "confirm | cancel | reschedule | join_waitlist | decline | null",
  "confidence": 0.0
}
```

Input: the client's message, the names of the company's active services and the non-sensitive booking field keys of those services (loaded by the session service every turn); never sensitive values or one-time codes.

Validated with Pydantic. Invalid → retry once with the validation error appended; still invalid → `escalate`.

### 12.3 Model registry

Each model node reads `{provider, model, base_url, temperature, max_tokens, timeout_ms, fallback_model, escalation_model}` from `model_registry` (company row overrides global row; cached 60 s). A `ChatModelFactory` builds the LangChain chat model for the provider; `timeout_ms` bounds each request for every provider (Bedrock: connect and read timeouts, at most one retry, as the other providers). A provider error (the provider's API or transport error, a timeout) moves on to the fallback; any other error (e.g. a model without structured output) propagates. Changing a model is configuration only. Local models must support tool calling.

Phase 8: no registry rows are seeded; a node without a row has no model (`ModelUnavailableError`) and degrades (classification unclear, escalation, fixed texts, no FAQ answer). Credentials come from each provider's standard environment variables (`ANTHROPIC_API_KEY`; `OPENAI_API_KEY` for `openai_compatible`, whose URL is `base_url`; AWS default credentials and `AWS_REGION` for `bedrock`; Google default credentials, `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION` for `vertex`; `base_url` for `ollama`); a model that cannot be built (e.g. missing credentials) is unavailable. `fallback_model` (same provider and settings) answers when the main model raises a provider error; invalid structured output is not retried by the factory. `understand_message` retries invalid output once with the validation error (locations and messages only, never the rejected values); a second invalid answer, or an unavailable model, goes to the escalation model (`escalation_model` of the node, same provider, else the `escalate` node's model); if that fails too the turn is marked `escalation_failed`.

| Node | Tier | Development default |
| --- | --- | --- |
| `detect_language_fallback` | small | `anthropic` / `claude-haiku-5-5` |
| `understand_message` | small, escalation mid | `claude-haiku-5-5` → `claude-sonnet-5-5` |
| `match_service_fallback` | small | `claude-haiku-5-5` |
| `answer_question` | small | `claude-haiku-5-5` |
| `classify_reply` | small | `claude-haiku-5-5` |
| `write_reply` | small | `claude-haiku-5-5` |
| `translate_pivot` | small | `claude-haiku-5-5` |
| `escalate` | mid | `claude-sonnet-5-5` |
| `handoff_summary` | small | `claude-haiku-5-5` |
| `translate_templates` (offline) | mid | `claude-sonnet-5-5` |
| `evaluation_judge` (offline) | mid | `claude-sonnet-5-5` |

Evaluation (T-P8-17): `tests/eval/data/<node>.jsonl` hold ≥ 50 labelled Romanian and English cases for `understand_message` (intent, part of day) and `classify_reply`; `uv run pytest -m eval` runs them against `EVAL_MODELS` (`provider:model[@base_url]`, comma separated) and reports accuracy per language, tokens (from the provider's usage) and cost (prices from `tests/eval/prices.json`). A model whose provider credentials are unset or blank (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `AWS_REGION`, `GOOGLE_CLOUD_PROJECT`; Ollama none) is skipped with a message naming them and recommending, as `EVAL_MODELS` values, Anthropic, OpenAI (`openai_compatible`), Google (`vertex`) or a local Ollama model, marking `[ready]` those whose credentials are set. Without `EVAL_MODELS` the first ready one is evaluated: `anthropic:claude-haiku-5-5` (`ANTHROPIC_API_KEY`), `openai_compatible` (`OPENAI_API_KEY` and the model id in `EVAL_OPENAI_MODEL`), `vertex` (`GOOGLE_CLOUD_PROJECT` and `EVAL_VERTEX_MODEL`), else `ollama:llama3.1@http://localhost:11434`; an Ollama that does not answer `/api/tags` within 2 s skips with the same message.

Development uses the Anthropic API with test data only. Production with real client data must use an EU-processing route (Claude on AWS Bedrock or Google Vertex in an EU region, Mistral, or self-hosted Ollama). Model choice per node: the cheapest model meeting the node's accuracy target on its evaluation dataset (`tests/eval/`, Langfuse datasets).

### 12.4 Cost controls

Templates for all fixed messages; small model by default; prompt caching for fixed instructions and the company service list; `max_turns_per_session`; model never sees OTP codes or fields marked `sensitive` beyond what the node needs.

---

## 13. Non-functional requirements

| Area | Requirement |
| --- | --- |
| Performance | 95% of API reads (services, availability) < 300 ms; booking commit < 1 s; chat reply < 3 s including model; reminders and waitlist offers sent within 1 min of due time |
| Availability | 99.9% monthly |
| Volume baseline | Per company up to 1,000 appointments/day and 100 concurrent sessions |
| Concurrency | No double booking under concurrent requests (section 11.3), proven by tests |
| Security | OAuth 2.0 / OIDC per RFC 9700 (section 10.4); MFA for admins; 5-minute access tokens; API keys hashed, prefixed, checksummed, expiring; secrets shown once; webhook secrets encrypted at rest; per-key, per-IP and per-phone rate limits; Twilio and Brevo callbacks verified; HTTPS only; tokens and keys never logged |
| Tenant isolation | RLS plus application checks; tests for cross-tenant access |
| Reliability | Idempotent jobs (row locks, unique keys); notification retries with fallback; webhook retries and dead letters |
| Audit | Every appointment state change recorded with actor, channel, time |
| Observability | Langfuse traces per graph node with model, tokens, cost, latency; JSON logs with request id and company id; no personal data in logs |
| Accessibility & language | All client text translatable; any language, Romanian included |
| Hosting | EU only for app, database, Keycloak, Langfuse, email (Brevo) and production model route |

---

## 14. Data retention and privacy

Each company is the controller; the platform is the processor. Periods are configurable per company (`retention_policy`); a nightly job applies them, including removal from backups by backup expiry.

| Data | Default retention | At the end |
| --- | --- | --- |
| Conversation transcripts (`messages`) | 90 days after session end | Deleted |
| Appointments | 24 months after the appointment | Anonymised (client link and booking data removed) |
| No-show count | Rolling 12 months | Drops out of the count |
| Waitlist entries | 30 days after end | Deleted |
| Notification logs | 90 days | Deleted |
| Audit log | 24 months | Deleted |
| Security events | 24 months | Deleted |
| Clients with no active appointment | 24 months after last activity | Deleted |
| Consent records | As long as the client | Deleted with the client |

Erasure requests run immediately except data a law requires the company to keep. Export returns all data held about a client. Health companies: booking data is not the medical record.

---

## 15. Implementation phases (TDD plan)

Each phase: write the listed tests first (they fail), then implement until they pass, then meet the definition of done in `AGENTS.md`. Test ids are stable; keep them in test names.

### Phase 0 — Foundations

**Goal:** a runnable, tested skeleton.
**Build:** `pyproject.toml` with the stack of 4.1; app factory; settings; `/health` and `/ready`; problem+json error handler; request-id middleware; JSON logging; `docker-compose.yml` with PostgreSQL 16 (the root file `include`s `deploy/compose/compose.dev.yml`, DEPLOYMENT.md 18); Alembic initialised with the first migration `0001` creating the `btree_gist` and `citext` extensions; `tests/fakes` with `FakeClock` and seeded `RandomSource`; Postgres testcontainer fixture with per-test rollback; CI workflow running ruff, mypy, pytest.

| Test | Behaviour |
| --- | --- |
| T-P0-01 | `GET /health` → 200 `{"status":"ok"}`; `GET /ready` → 200 when the database is reachable and migrations are at head, else 503 (DEPLOYMENT.md 10) |
| T-P0-02 | Unknown route → 404 problem+json with `code = not_found` |
| T-P0-03 | Alembic `upgrade head` on an empty container database succeeds; `downgrade -1` succeeds |
| T-P0-04 | `FakeClock` returns the fixed time and advances on demand |
| T-P0-05 | Generated OpenAPI validates with `openapi-spec-validator` |
| T-P0-06 | Logs are JSON with `request_id`; the `Authorization` header never appears |

### Phase 1 — Data model and integrity

**Goal:** the full schema of section 11 with constraints, triggers and RLS, plus SQLAlchemy models and repositories.

| Test | Behaviour |
| --- | --- |
| T-P1-01 | Overlapping active appointment on a capacity-1 resource is rejected (`exclusion_violation`) |
| T-P1-02 | Back-to-back `[10:00,10:30)` and `[10:30,11:00)` are both accepted |
| T-P1-03 | A cancelled appointment frees its slot |
| T-P1-04 | Capacity-2 resource: two overlapping accepted, third rejected |
| T-P1-05 | 10 concurrent inserts for one slot: capacity-2 → exactly 2 committed; capacity-1 → exactly 1 |
| T-P1-06 | `expire_holds()` turns expired holds into `expired`; the slot becomes bookable |
| T-P1-07 | Check constraints: hold without expiry, cancel without reason, client-less non-waitlist hold → rejected |
| T-P1-08 | Overlapping schedule blocks for one resource rejected; two resources in one location at overlapping times rejected |
| T-P1-09 | Overlapping stay rules for one room type rejected |
| T-P1-10 | Insert and each status change write an `appointment_events` row with actor settings |
| T-P1-11 | RLS as `app_api`: company B sees 0 rows of A; inserting a row for A is refused; global model rows readable |
| T-P1-12 | Reference codes match `^APT-[2-9A-HJ-NP-Z]{6}$`, unique per company, regenerated on collision |
| T-P1-13 | Client needs phone or email; phone must be E.164 |

### Phase 2 — Identity, auth, tenancy and Admin API

**Goal:** Keycloak realms and bootstrap CLI, JWT validation, principals and scopes, platform endpoints, company users, API keys, security events, tenancy context, idempotency, pagination, errors; all Admin endpoints of 10.2.
**Large phase — implement in three chunks:** (a) auth core T-P2-01–03, T-P2-05–07, T-P2-18–28, T-P2-42–44; (b) platform, users and keys T-P2-04, T-P2-29–41; (c) Admin catalogue T-P2-08–17. Chunk (a) also builds the endpoints its tests need: `GET /v1/me`, `GET/PATCH /v1/company`, `GET/POST /v1/service-categories`, `GET /v1/services/{id}`, `GET /v1/resources` (chunk (c) completes the catalogue). T-P2-04 moves to (b) because it needs `POST /v1/api-keys`. T-P2-35 is split: users, API keys and security events in (b); webhook endpoints in (c); GDPR export and erasure in Phase 9 (T-P9-04), when those routes are built. T-P2-31's worker half is the tested rule `may_send_messages(status)`; the Phase 5 worker must use it. Realm files are built in (a) (T-P2-43/44); Keycloak in `compose.dev.yml`, `keycloak-config-cli` and T-D-06 in (c). Per-environment redirect URIs in the realm files (they hold local values today) move to Phase 10 with the staging and production deploy.
**Testing note:** unit and API tests sign tokens with a locally generated RSA key pair and serve the JWKS through `respx`; the IdP admin API is faked through `IdentityProviderPort`. Only T-P2-43 starts a real Keycloak container.

| Test | Behaviour |
| --- | --- |
| T-P2-01 | Missing or malformed credential, invalid JWT or revoked API key → 401 `unauthorized` |
| T-P2-02 | Key without the route's scope → 403 `insufficient_scope` |
| T-P2-03 | Company A's token or key cannot read company B's service (404), proven through RLS |
| T-P2-04 | Created key secret shown once; listings never contain it; only a hash is stored |
| T-P2-05 | Same `Idempotency-Key` + same body → same response; different body → 422 `idempotency_mismatch` |
| T-P2-06 | Cursor pagination is stable; `limit` > 200 → 422 |
| T-P2-07 | `PATCH /company` validates policy fields (e.g. `hold_minutes = 0` → 422) |
| T-P2-08 | Service rules: interval needs duration; night range needs check-in/out; fee amount and currency together |
| T-P2-09 | Resource CRUD; capacity ≥ 1 |
| T-P2-10 | Schedule overlap → 409 `schedule_overlap`; location clash → 409 `location_conflict` |
| T-P2-11 | Closed exception over active appointments returns them as `affected_appointments` |
| T-P2-12 | Overlapping stay rule → 409 |
| T-P2-13 | Template upsert is unique per key, channel, language |
| T-P2-14 | Webhook URL must be https; signing secret shown once |
| T-P2-15 | Model registry: company override shadows global; delete restores global |
| T-P2-16 | Unit: effective policy = service override ?? company default, for every policy field |
| T-P2-17 | Contract: every Admin response matches the OpenAPI schema |
| T-P2-18 | Valid `customers` token with one organization and `company_admin` → company principal with scopes `admin`, `staff`, `booking`, `conversation` |
| T-P2-19 | Expired or not-yet-valid token beyond 60 s leeway → 401 `token_expired` |
| T-P2-20 | Wrong `iss`, missing `aud` `appointments-api`, or unknown `azp` → 401 |
| T-P2-21 | `alg: none`, `HS256` signed with the public key, or an algorithm outside the allowlist → 401 |
| T-P2-22 | Unknown `kid` triggers one JWKS refetch (rate-limited to once a minute); still unknown → 401 |
| T-P2-23 | ID token or refresh token presented as an access token → 401 |
| T-P2-24 | `customers` token with no or several organizations, or an unknown organization → 403 `no_company` |
| T-P2-25 | Platform token gets only `platform`: tenant endpoints → 403 `insufficient_scope`; `app_platform` role cannot select from `appointments` |
| T-P2-26 | `staff` token can use Staff endpoints and gets 403 on Admin endpoints |
| T-P2-27 | Suspended company: its tokens and keys → 403 `company_suspended` within the 60 s cache; reactivation restores access |
| T-P2-28 | Disabled company user → 401 within 60 s although the token is unexpired |
| T-P2-29 | `bootstrap-platform-admin` creates the first platform admin with update-password and MFA required actions; second run is a no-op; `--additional` adds another |
| T-P2-30 | `POST /v1/platform/companies` creates the company, the IdP organization and the first admin invitation; duplicate slug → 409; security event written |
| T-P2-31 | Suspend and reactivate write security events; worker jobs send nothing for a suspended company |
| T-P2-32 | Platform admins list all companies; company principals calling `/v1/platform/*` → 403 |
| T-P2-33 | Company admin invites a `staff` user through the IdP; listed as `invited`; first valid token makes them `active` |
| T-P2-34 | Removing, disabling or demoting the last active `company_admin` → 422 `last_admin` |
| T-P2-35 | API keys (even with `admin`) calling users, API keys, webhook endpoints, export or erasure → 403 `user_token_required` |
| T-P2-36 | Key scopes outside the creator's scopes, `platform`, or more than `conversation` on a publishable key → 422 |
| T-P2-37 | Key format and checksum: malformed or bad-checksum keys rejected without a database query; only the SHA-256 hash stored; secret returned once |
| T-P2-38 | `expires_at` default 365 days, more than 730 → 422; expired key → 401 `key_expired` |
| T-P2-39 | Rotation returns a new key; the old key works until the grace period ends, then 401 |
| T-P2-40 | Publishable key without an allowed `Origin` → 403 `origin_not_allowed`; its rate limit is stricter |
| T-P2-41 | Security events written for every BR-24 case; companies see only their own; platform sees all |
| T-P2-42 | `GET /v1/me` returns principal type, company, roles, scopes and expiry for a user token and for an API key |
| T-P2-43 | Slow: Keycloak testcontainer with `test-realm.json`; a seeded user's real token is accepted end to end (the test realm alone may enable a direct-grant test client) |
| T-P2-44 | Realm export lint for `platform-realm.json` and `customers-realm.json`: no implicit or direct-access grants, PKCE S256 on public clients, access token ≤ 300 s, refresh rotation on, audience mapper present, MFA required action set, self-registration off |

### Phase 3 — Availability engine

**Goal:** pure slot and stay computation in `domain/slots.py`, exposed by `GET /v1/availability` and `GET /v1/stay-availability`.
**Decisions (BR-01, BR-02):** per resource, schedule blocks (wall-clock times in the company zone) and extra openings are merged per location into continuous openings, and the slot grid (duration + buffer) starts at each opening's start, stepped in real (UTC) time. A slot occupies `[start, start + duration)`; the buffer only spaces the grid, and the slot's duration must fit inside the opening. Closures remove slots without moving the grid; extra openings win over closures; company-wide exceptions apply to every resource. A slot is free while fewer than `capacity` active appointments overlap it, as the capacity trigger counts; a `held` row whose `hold_expires_at` has passed counts as free (availability never writes; holds expire before booking, BR-04). No deployment work in this phase (DEPLOYMENT.md 19.2).

| Test | Behaviour |
| --- | --- |
| T-P3-01 | Block 09:00–12:00, 30-min service → 6 slots starting 09:00 |
| T-P3-02 | 10-min buffer → slot starts every 40 min; last slot ends inside the block |
| T-P3-03 | Closed exception removes overlapping slots; company-wide exception applies to all resources |
| T-P3-04 | Extra opening adds slots outside blocks |
| T-P3-05 | Held/booked/confirmed remove slots; cancelled/expired do not |
| T-P3-06 | Capacity-2 slot stays available until two overlapping active appointments |
| T-P3-07 | `party_size > seats` excludes the table |
| T-P3-08 | Slots before now + `min_lead_minutes` or after `max_horizon_days` are excluded |
| T-P3-09 | Schedule block validity dates are respected |
| T-P3-10 | DST (29 Mar 2026, 25 Oct 2026, Europe/Bucharest): local wall times kept, UTC correct |
| T-P3-11 | Property: no slot overlaps an active appointment on a capacity-1 resource; every slot lies inside an opening |
| T-P3-12 | Nearest first; default limit = `slots_shown`; filters `part_of_day`, `resource_id[]` |
| T-P3-13 | Empty result carries `none_reason`: `no_capacity`, `outside_booking_window`, `no_resources` |
| T-P3-14 | Stay search returns rooms free every night; partly booked rooms excluded |
| T-P3-15 | Stay rules (min/max nights, closed to arrival/departure, advance days) → 422 `stay_rule_violation` |
| T-P3-16 | Slow-marked: availability for one resource over 60 days < 300 ms p95 on seeded data |

### Phase 4 — Booking API

**Goal:** holds, commit, confirm, cancel, reschedule, client verification, booking policies; state machine module.
**Decisions:** holds are for interval services only in Phase 4 (night-range holds come with the conversation flow that needs them). BR-03 is checked at hold and again at commit (inclusive at both ends, as availability applies it). BR-08 counts the client's `booked` and `confirmed` appointments of the service whose end is still ahead; holds do not count. Until Phase 6 computes restrictions, `clients.restriction` is `{action: block|limit_active, limit?}`, in force while `restricted_until` is unset or ahead: `block` → 422 `client_restricted` at hold and commit, `limit_active` lowers the BR-08 limit (`warn` restricts nothing); the company's instructions for restricted clients arrive in Phase 6 (which replaces this stored restriction with a computed one). Commit and hold release need no client token (the hold id is an unguessable UUID from the same flow). Clients may cancel or reschedule until exactly `cancellation_cutoff_minutes` before start (inclusive). Until Phase 5 brings templates, consent checks (BR-12) and the per-phone OTP rate limit, the code is sent as fixed text and the Twilio/Brevo ports are unconfigured adapters that refuse every send; confirmation does not yet touch reminders (Flow B 4) and nothing is notified. No deployment work in this phase (DEPLOYMENT.md 19.2).

| Test | Behaviour |
| --- | --- |
| T-P4-01 | Hold → `held`, `hold_expires_at = now + hold_minutes` |
| T-P4-02 | Hold on a taken slot → 409 `slot_taken` with nearest `alternatives` |
| T-P4-03 | Commit before expiry → `booked`, fee snapshot copied, reference code returned |
| T-P4-04 | Commit after expiry → 409 `hold_expired` |
| T-P4-05 | Missing required booking fields → 422 `missing_fields` |
| T-P4-06 | Outside booking window → 422 `booking_window` |
| T-P4-07 | Over per-client limit → 422 `client_limit` |
| T-P4-08 | Blocked client → 422 `client_restricted` |
| T-P4-09 | Concurrent holds on one capacity-1 slot → exactly one succeeds |
| T-P4-10 | OTP: code sent through `FakeMessaging`; identical response for unknown clients; right code → token; 5 wrong → `code_invalid`; expired → `code_expired` |
| T-P4-11 | Booking-scope reads need the client's token; another client's token → 404 |
| T-P4-12 | Confirm `booked` → `confirmed`; confirm `cancelled` → 409 `invalid_transition`; stale `If-Match` → 412 |
| T-P4-13 | Client cancel before cutoff → `cancelled`, reminders cancelled, waitlist hook called; after cutoff → 422 `past_cutoff` + inbox item |
| T-P4-14 | Staff cancel after cutoff is allowed |
| T-P4-15 | Reschedule: new `booked` with `rescheduled_from_id`, old `cancelled` (`rescheduled`), atomically; failure leaves the old one untouched |
| T-P4-16 | Releasing a hold → `expired`, slot free |
| T-P4-17 | Every transition writes an audit event with actor and channel |
| T-P4-18 | Commit with a repeated `Idempotency-Key` returns the same appointment |
| T-P4-19 | Unit: every allowed transition of 5.2 succeeds; forbidden samples raise `invalid_transition` |

### Phase 5 — Notifications, reminders, inbound callbacks, webhooks

**Goal:** notification service with templates and fallback; worker with reminder, deadline and hold-expiry jobs; Flow B; Twilio/Brevo adapters behind ports; outgoing webhooks.
**Decisions:** notifications use the outbox of section 9. The worker (`appointments worker`, `DATABASE_URL` as `app_jobs`) runs each job until nothing is due, then sleeps `WORKER_POLL_SECONDS`; every job claims one row per transaction with `FOR UPDATE SKIP LOCKED`, sets that row's company as tenant context and uses `may_send_messages`. A row whose processing raises is rolled back, logged (job and row id) and counted as a failure, and that worker passes over it for 5 minutes, so the rows due after it still run (one bad row never stops a job for every company); a failure before any row is claimed ends that job's pass. Reminders (BR-09) are scheduled at commit and reschedule from the effective `reminder_offsets_minutes`, largest first; an offset at or before booking time is skipped; quiet hours are `[quiet_hours_start, quiet_hours_end)` in company wall time (equal bounds: none); a shifted reminder whose start of quiet hours is already past is sent at the next worker run. A due reminder is sent only while the appointment is `booked` and not started (else `skipped`; no channel → `failed`). Confirming skips every remaining pending reminder (no same-day exception in v1). Reminder replies (Flow B 3-6): a reply from the client's own number counts as verified (BR-07); buttons `<choice>:<reference_code>` and SMS keywords `1`/`2`/`3` are read in code, free text by the `classify_reply` node (unavailable model or invalid output → unclear). Confirm → `confirmed` + `confirmation_received`; cancel → Flow C cancel at once (cutoff applies; past it, `past_cutoff` to the client and an inbox item); reschedule → `reschedule_requested` with the link. Replies go back on the channel they came from. Unclear replies are counted per appointment over its reminder messages: the first repeats the reminder on the reply channel, the second creates one inbox item `unclear_reply`, later ones change nothing. A reply at or after the appointment start changes nothing, button or not, and never reaches a model. The deadline job (BR-10) handles `booked` appointments whose start is still ahead once `start − confirmation_deadline_minutes` has passed (effective policy): `auto_cancel` → `cancelled` (`auto_deadline`, system actor), reminders cancelled, capacity-freed hook, `auto_cancelled` queued, `appointment.auto_cancelled` emitted; `keep_unconfirmed` → one inbox item `unconfirmed` per appointment. The hold-expiry job turns every `held` row at or past `hold_expires_at` into `expired` and runs the capacity-freed hook. Job order per pass: holds, deadlines, reminders, daily agenda, notifications, webhooks. The worker serves plain-text `/metrics` on `WORKER_METRICS_PORT` (9100; rows and failures per job, `appointments_worker_up`) for its container healthcheck; `compose.dev.yml` has a `worker` service under the `worker` profile (DEPLOYMENT.md 19.2). Twilio sends WhatsApp templates by Content template friendly name (cached 10 minutes) with variables numbered in body order, and asks for status callbacks; Twilio and Brevo adapters are used once all their variables are set.

| Test | Behaviour |
| --- | --- |
| T-P5-01 | Templates render placeholders; times in company zone with zone name; sensitive services use generic wording on SMS |
| T-P5-02 | Confirmation goes to the preferred channel with consent; no consent → next channel; none → no send, logged |
| T-P5-03 | Send failure falls back WhatsApp → SMS → email |
| T-P5-04 | Status callback `failed` triggers fallback; `delivered` updates the row |
| T-P5-05 | Booking creates one reminder per offset; past offsets skipped |
| T-P5-06 | Quiet-hour shifting, both branches of BR-09 |
| T-P5-07 | Two workers: each due reminder sent exactly once |
| T-P5-08 | Confirm by button, keyword `1`, or free text (classify with `FakeChatModel`) → `confirmed` + thanks |
| T-P5-09 | Cancel reply → Flow C cancel; reschedule reply → reschedule conversation |
| T-P5-10 | Unclear twice → stays `booked` + inbox `unclear_reply` |
| T-P5-11 | Replies after start time are not confirmations |
| T-P5-12 | Several upcoming appointments → system asks which |
| T-P5-13 | Deadline: `auto_cancel` → cancelled (`auto_deadline`), notified, waitlist hook; `keep_unconfirmed` → inbox `unconfirmed` |
| T-P5-14 | Hold-expiry job releases expired holds |
| T-P5-15 | Valid Twilio signature accepted, invalid → 403; Brevo token checked |
| T-P5-16 | Webhooks: HMAC verifies in test; retry with backoff on 5xx; `dead` after 8 attempts; manual retry requeues; same event id across attempts |
| T-P5-17 | Staff alerts reach inbox email and staff WhatsApp, SMS as fallback |
| T-P5-18 | Daily agenda job sends next day's list |

### Phase 6 — Staff API and no-show policy

**Goal:** agenda, outcomes, payment status, no-show evaluation and restrictions, inbox.
**Decisions (BR-15):** a client's standing is computed from their appointments at `now` (`domain/no_shows.py`), never stored, so restrictions lift by themselves (T-P6-07). Counted marks: `no_show` appointments, unless excused or (with `prepaid_exempt`) `partly_paid`/`paid`; with `counts_late_cancellation`, also cancellations for `client_request` or `staff_request` made after `start − cancellation_cutoff_minutes` (the effective cutoff of the appointment's service; `auto_deadline` and `rescheduled` never count). A mark counts while `now` is before the same company wall time `window_months` calendar months after its start (day clamped to the month's end). The action in force is the one with the highest `count` not above the client's count; `until` is when the count drops below that threshold. Booking (hold and commit) uses the effective no-show policy of the service; reads without a service (client reads, session start) use the company default. Policies are counted over all the client's services. `block` → 422 `client_restricted` with `instructions` (the policy's optional `restricted_client_instructions`, else null); `limit_active` lowers the BR-08 limit; `warn` restricts nothing. Clearing a restriction stores `clients.restriction = {cleared_at}`: marks recorded at or before it (`outcome_marked_at`, else `cancelled_at`, else the start) stop counting. Reclassifying a no-show keeps it `no_show` (SPEC 5.2 keeps it final) and sets `outcome_excused_at`, so it never counts again. `services/no_shows.client_standing` gives the standing for the session greeting (`warn`) and session start (`block`); Phase 8 wires it into the conversation (no sessions exist before then). Outcomes and payment are `staff` scope and accept `If-Match`. No deployment work in this phase (DEPLOYMENT.md 19.2).

| Test | Behaviour |
| --- | --- |
| T-P6-01 | Agenda groups the day's appointments by resource with statuses |
| T-P6-02 | Outcome before start → 422 `not_yet_started`; second marking → 422 `already_marked`; valid marks set `completed` / `no_show` |
| T-P6-03 | `outcome_missing=true` lists past unmarked `booked`/`confirmed` |
| T-P6-04 | Payment status update; `partly_paid` requires an amount |
| T-P6-05 | No-show count over the window; prepaid exempt; late cancellations count only when enabled |
| T-P6-06 | Actions: count 1 → warning in next greeting; 2 → one active booking max; 4 → `client_restricted` at session start and booking |
| T-P6-07 | Restriction lifts when the count drops below the threshold (clock advanced) |
| T-P6-08 | Staff clear a restriction and reclassify a no-show |
| T-P6-09 | Inbox list and close; `inbox_item.created` webhook fired |
| T-P6-10 | Events endpoint returns the audit trail in order |

### Phase 7 — Waitlist

**Goal:** Flow D with all offer modes.
**Decisions:** the capacity-freed hook (`services.waitlist.Waitlist`) offers the freed appointment's slot (its service, resource and start; interval services only) in the transaction that freed it, if the slot is still free as availability computes it (booking window included). New schedule blocks and extra openings do not trigger offers in v1. A released waitlist hold (it never had a client) is not offered again: its slot becomes public. Matching (`domain/waitlist.py`): `waiting` entries of the service whose resource is unset or the slot's, whose `[from, to)` contains the slot start, at a preferred time, with `party_size ≤ seats`; never an entry already offered this slot, one that had `max_offers_per_entry_per_day` offers on the company-local day of sending, a blocked client (BR-15) or a client without a consented channel and contact (BR-12; skipped, stays `waiting`). Priority `longest_waiting` = earliest `joined_at` first, `most_recent` the reverse. A round offers to 1 (`sequential`), `batch_size` (`batch`) or all (`broadcast`) of them; the next round starts once every offer of the current one is closed (declined, timed out, or the entry withdrawn). Offer window: near (`offer_window_near_minutes`) when the slot starts within `near_threshold_hours` of sending, else far; it ends at the latest at the slot start. With `waitlist_first`, a client-less `waitlist_offer` hold keeps the slot; each round extends it to the round's deadline; when nobody is left (or no time before the start) it expires without a new waitlist round and the slot is public. Without `waitlist_first`, offers carry no hold (`hold_id` null) and a next round needs the slot still free. Quiet hours (BR-09 bounds): a round found in quiet hours is sent at their end (offers' `offered_at`, the notification's `send_after`, and the window start there); if that is not before the slot start, no round is made. Accepting books the hold (or a new hold for the client, if the slot is still free); other open offers of the slot become `taken`, their entries `waiting`, and their clients get `waitlist_offer_taken`. Lock order everywhere: the slot (the waitlist hold row, else a transaction advisory lock on resource and start), then offers, then entries; concurrent accepts queue on the slot (T-P7-06). Worker jobs: `waitlist_offers` times out open offers past `expires_at` (`expired`, entry `waiting`, `waitlist.offer_expired`, next round) and runs before `holds`, which leaves waitlist holds with open offers to it; so do `expire_holds` (called by hold requests; migration `0018`) and availability, which counts such a hold as taken even past its `hold_expires_at`; `waitlist_entries` expires `waiting`/`offered` entries whose range has ended and that have no open offer (an offer ends by its slot start, inside the range) and queues `waitlist_expired`. Job order per pass: waitlist offers, holds, deadlines, reminders, daily agenda, waitlist entries, notifications, webhooks. Replies to offers by WhatsApp/SMS come with the conversation channel in Phase 8. No deployment work in this phase (DEPLOYMENT.md 19.2).

| Test | Behaviour |
| --- | --- |
| T-P7-01 | Join; over limit → 422 `waitlist_limit`; leave → `withdrawn` |
| T-P7-02 | A freed slot finds entries matching service, resource, range, preferred times, party size |
| T-P7-03 | `waitlist_first` creates a client-less hold lasting the offer window (near vs far) |
| T-P7-04 | Offer modes: sequential → 1, batch → `batch_size`, broadcast → all; in priority order |
| T-P7-05 | First accept → `booked` with that client; entry `fulfilled`; other offers `taken` and notified; their entries back to `waiting` |
| T-P7-06 | Concurrent accepts → exactly one booking |
| T-P7-07 | Declines/timeouts move to next entries; none left → hold released, slot public |
| T-P7-08 | At most `max_offers_per_entry_per_day` offers per entry |
| T-P7-09 | Entry expires at the end of its range and the client is told |
| T-P7-10 | Offers respect consent and quiet hours |

### Phase 8 — Conversation graph and model layer

**Goal:** model registry and factory, LangGraph graph of 12.1, Conversation API, WhatsApp inbound channel.

| Test | Behaviour |
| --- | --- |
| T-P8-01 | Registry resolution; factory builds models for `anthropic`, `openai_compatible` (with `base_url`), `ollama` without network calls |
| T-P8-02 | `understand_message`: valid output parsed; invalid once → retry with error; invalid twice → escalation model used |
| T-P8-03 | "mâine după-amiază" and "tomorrow afternoon" resolve to the right range in the company zone (fixed clock); numeric dates are day first; a clock time in the phrase (or the model's `time`) gives the wanted start |
| T-P8-04 | Service matched by fuzzy name in Romanian and English; ambiguity → list |
| T-P8-05 | Flow A happy path through `/v1/sessions` with `FakeChatModel`: book → slots → pick → summary → confirm → `booked` + notification; a typed free day and time is held like a pick, a taken one shows the nearest times; *next free day* lists the first later day with free slots |
| T-P8-06 | A1: no availability → waitlist offered and joined; a closed day or a typed time outside the hours → nearest slots without a waitlist; `POST /v1/waitlist-entries` without a scheduled time → 422 `outside_schedule` |
| T-P8-07 | A2: slot lost at commit → alternatives shown |
| T-P8-08 | A4: answers come only from FAQ content passed to the node |
| T-P8-09 | A5: three unrecognised turns → inbox `not_understood`, session `handed_off` |
| T-P8-10 | A6: idle timeout releases the hold |
| T-P8-11 | A7: existing appointment shown with keep / reschedule / book another |
| T-P8-12 | Inbound WhatsApp starts or continues a session; reminder replies route to Flow B |
| T-P8-13 | Romanian in → Romanian out; a pivot language calls the translate node in and out |
| T-P8-14 | Model inputs never contain OTP codes or `sensitive` field values |
| T-P8-15 | `max_turns_per_session` reached → handoff |
| T-P8-16 | Session resumes after restart from the Postgres checkpoint (new graph instance, same thread id) |
| T-P8-17 | Opt-in `-m eval`: ≥ 50 cases per language (ro, en) for `understand_message` and `classify_reply`; reports accuracy, tokens and cost per model |

### Phase 9 — Observability, retention, GDPR, templates

**Decisions:** *Traces (T-P9-01):* the API exports OpenTelemetry spans over OTLP/HTTP to Langfuse (`<LANGFUSE_HOST>/api/public/otel`, basic auth with the project keys) when `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set, else nothing is exported. Each client turn is one trace: a root span `conversation_turn` (`langfuse.session.id` = session id, company id, channel, language) with one child span per graph node run. A node that called models is a Langfuse generation: `gen_ai.system` and `gen_ai.request.model` (every provider and model it used, comma separated, in call order), summed `gen_ai.usage.input_tokens` / `output_tokens` as the provider reported them, `appointments.model_calls`, and `gen_ai.usage.cost` in USD from `src/appointments/observability/model_prices.json` (per million tokens; configuration), left out when a model it used has no price. Spans carry ids and numbers only, never prompts, replies, message text or contacts. *Logs (T-P9-02):* code logs ids only; the JSON formatter also masks E.164 numbers (`+…`, `%2B…`) as `[phone]` and email addresses as `[email]` in messages, string fields and exception text (database errors quote values), and the HTTP client loggers (`httpx`, `httpcore`, whose request lines carry full URLs) log only warnings. *GDPR (T-P9-04):* `GET /v1/clients/{id}/export` returns `{exported_at, client, consents, verifications (no code hashes), appointments (with service and resource names, events and reminders), waitlist_entries (with offers), sessions (with messages), notifications (to the client, or staff alerts quoting their contact), inbox_items}` at once. `POST /v1/clients/{id}/erasure` erases at once, in one transaction: `held` holds are released and future `booked`/`confirmed` appointments cancelled as a staff cancel (`staff_request`, reminders cancelled, capacity-freed hook, `appointment.cancelled`, nothing sent to the client); every appointment of the client is anonymised (`client_id`, `booking_data`, `payment_reference`, `session_id` removed, `anonymised_at` set; status, times, fee and audit stay); active waitlist entries are withdrawn (open offers declined, next round), then all entries are deleted with their offers; sessions with their messages and LangGraph checkpoints, notifications to the client or quoting their contact, stored idempotent responses naming the client and delivered or dead webhook deliveries naming them are deleted (pending deliveries carry ids only and still go out); inbox items of the client, its appointments or sessions lose the client and session and get the summary `[client data erased]`; the client row is deleted with consents, verifications and client tokens. No data is kept for legal reasons in v1. The answer `{client_id, erased_at, holds_released, appointments_cancelled, appointments_anonymised, waitlist_entries_deleted, sessions_deleted, notifications_deleted}` is stored in `client_erasures` (migration `0015`), and a repeated erasure answers it again (200); an unknown client → 404. Appointment events keep the client's id as audit actor (a bare id, nothing else). *Retention (T-P9-03):* the worker job `retention` (last in each pass) runs once per company per company-local day from 03:00 company time, for every company (a suspended company's data ages out too), one company per transaction (`FOR UPDATE SKIP LOCKED`, `companies.retention_run_on`), with the company's `retention_policy` (missing fields take the defaults of section 14). Day periods count real time back from now; month periods are calendar months back at the same company wall time (day clamped, as the no-show window). Rules: messages of sessions that ended before the cutoff are deleted with the sessions' LangGraph checkpoints (the session row stays; open sessions are never touched); appointments whose end is before the cutoff are anonymised as in an erasure; waitlist entries whose `expires_at` is before the cutoff are deleted with their offers (and those offers' notifications); notifications created before the cutoff are deleted, any status; `appointment_events` and the company's `security_events` created before their cutoffs are deleted, and security events without a company after the default 24 months (UTC); clients without a `held`/`booked`/`confirmed` appointment whose `coalesce(last_activity_at, created_at)` is before the cutoff are erased exactly as by the erasure endpoint (actor `system`, consents with them). The no-show count needs no job (BR-15 computes it over its window). *Template translation (T-P9-05):* `POST /v1/message-templates/translate` (`admin`; API keys allowed) `{languages (1–20), keys? (default all), channels? (whatsapp, sms, email; default all three)}` runs at once and answers 200 `{items: [created or replaced drafts], skipped: [{key, channel, language, reason}]}`. For each (language, key, channel) the source is the company's approved template in its `default_language`, else the built-in English default; reasons: `same_language` (target = source language), `approved_exists` (never replaced, no model call), `model_unavailable`, `invalid_output` (not in the schema, an email without subject, too long), `placeholders_changed` (the draft's placeholders must equal the source's). The `translate_templates` model gets the source subject and body only and returns `{subject, body}`; model calls run outside transactions. Drafts are stored `approved = false` (an existing unapproved draft is replaced; `whatsapp_template_name` copied from the source) and never used for sending until approved with `PUT`. *Deployment (DEPLOYMENT.md 19.2, T-P9-06, T-D-15, T-D-18):* Langfuse runs locally under the `langfuse` profile of `docker-compose.yml` (manual check in README); `compose.ops.yml`, alert rules with promtool unit tests and dashboards live in `deploy/`. The API serves `GET /metrics` (not in the OpenAPI document) and both processes record the metrics the alerts read (DEPLOYMENT.md 13.1); model calls are counted per node and outcome by a `ChatModelFactory` wrapper.

| Test | Behaviour |
| --- | --- |
| T-P9-01 | One trace span per graph node with model, tokens, cost (fake exporter) |
| T-P9-02 | Log scan: no phone numbers, emails or message text |
| T-P9-03 | Retention job applies every row of section 14 (fixed clock) |
| T-P9-04 | Export returns all client data; erasure removes/anonymises and is idempotent |
| T-P9-05 | Template translation job creates unapproved drafts per language |
| T-P9-06 | Langfuse added to `docker-compose.yml`; traces visible locally (manual check documented) |

### Phase 10 — Hardening and release

**Also:** the Phase 10 deployment work and `T-D-xx` tests of `DEPLOYMENT.md` 19.2. Earlier phases pick up the deployment items listed there.

| Test | Behaviour |
| --- | --- |
| T-P10-01 | Schemathesis run against the app: no 5xx, all responses match the schema |
| T-P10-02 | Load test (locust or k6) at the baseline volume meets section 13 targets |
| T-P10-03 | `pip-audit` and `bandit` clean; no secrets in the repository |
| T-P10-04 | Docker images build; `docker compose up` runs migrations and passes health checks |

Deliverables: deployment guide (EU hosting), runbook (jobs, dead letters, key rotation), environment variable reference.

**Decisions:** *Security headers (T-D-09):* every API response carries `Strict-Transport-Security: max-age=31536000; includeSubDomains`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`; JSON and problem+json responses also `Content-Security-Policy: default-src 'none'` (the `/docs` HTML does not); a request carrying a credential (`Authorization` or `X-Client-Token`), accepted or rejected, gets `Cache-Control: no-store`. The headers are set by the outermost middleware, so crash 500s carry them too. *Production configuration (T-D-19):* with `APP_ENV=production`, `Settings` (API and worker) fails validation, so the process does not start, when `ANTHROPIC_API_KEY` is set, when a required variable is unset or blank (`DATABASE_URL`, `PLATFORM_DATABASE_URL`, `OIDC_PLATFORM_ISSUER`, `OIDC_CUSTOMERS_ISSUER`, `KEYCLOAK_ADMIN_CLIENT_SECRET`, `WEBHOOK_SECRET_ENCRYPTION_KEY`, `PUBLIC_BASE_URL`; defaults do not count), or when the issuers or `PUBLIC_BASE_URL` are not `https://`; messages name variables only (settings errors never echo input values). Twilio, Brevo and Langfuse stay optional. The worker (`WorkerSettings`, least privilege) requires only `DATABASE_URL`, `WEBHOOK_SECRET_ENCRYPTION_KEY` and `PUBLIC_BASE_URL` (HTTPS), and also refuses `ANTHROPIC_API_KEY`; it never receives the Keycloak admin secret or the `app_platform` URL. In production the registry provider `anthropic` is blocked: `PUT /v1/model-registry/{node}` answers 422 `invalid_request` (`loc` `[body, provider]`) and `RegistryChatModelFactory` raises `ModelUnavailableError` for such a row (node, fallback or escalation), so the node degrades as without a model. Tests never see the developer's provider credentials (only `-m eval` does); T-D-19 sets them explicitly: production with EU-route credentials (OpenAI-compatible, Bedrock, Vertex) starts and still refuses `anthropic`, production with `ANTHROPIC_API_KEY` does not start. Alembic reads only `DATABASE_URL` (`DatabaseSettings`), so `migrate` needs no API secrets. *Schemathesis (T-P10-01):* `tests/api/test_T_P10_01_schemathesis.py` (marked `slow`) draws 25 derandomized cases per operation of the generated document and sends them through the in-process app as a company admin (platform routes: a platform admin); checks: no 5xx (except the `/ready` probe's documented 503), status code, content type and response schema conformance. It found that wall times were documented as `format: time` (RFC 3339 needs an offset) and accepted with an offset that was then dropped: company wall times (`quiet_hours_start`/`_end`, `check_in_time`/`check_out_time`) are now documented as `HH:MM[:SS]` (pattern) and a value with a UTC offset is 422 `invalid_request`. *Supply chain (T-P10-03):* `bandit` over `src` must report nothing (configured in `pyproject.toml`; reviewed exceptions are marked inline `# nosec <id> - reason`, never skipped globally) and runs in every test run; `pip-audit --strict --require-hashes` over the locked dependencies of every group must report no known vulnerability; it needs the internet, so it carries the pytest marker `network` and runs nightly, not in `ci.yml`. Secrets are T-D-13. Markers `staging` (against `STAGING_*` targets, else a local staging-like stack) and `drill` (restore drill) are excluded from `ci.yml`'s test jobs. *Per-environment files:* `scripts/render_config.py` renders the per-role env files from the decrypted SOPS document (values quoted so compose reads them verbatim; mode 0600), the realm files with the environment's URLs (the Phase 2 note: realm files in git keep local values; production gets no `test-realm`) and `prometheus.yml` (DEPLOYMENT.md 6.3, 8, 13). *Webhook key rotation (runbook R-07):* `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` (optional) is tried after the current key when decrypting, never for encrypting, in the API and the worker; `appointments reencrypt-webhook-secrets` (DATABASE_URL as `app_jobs`) re-encrypts, in one transaction over every company with rows locked, each secret only the previous key opens, prints the count and never the keys; a secret no key opens aborts the run; a second run changes nothing. *Backups (DEPLOYMENT.md 14):* `deploy/backup/backup.sh` streams `pg_dump --format=custom` of each database to an rclone crypt remote, deletes dumps past the retention, and only after every database succeeded writes `backup_last_success_timestamp_seconds{kind}` (each of `BACKUP_KINDS`) for node-exporter's textfile collector; `BackupMissing` alerts when either kind is older than 26 h or missing, and the `KeycloakDown` alert also covers the external `auth` probe (T-D-20). *Compose up (T-P10-04):* `tests/deploy/test_compose_up.py` builds the app, Keycloak, Caddy and backup images and starts `compose.staging.yml` locally (`tests/deploy/stack.py`: throwaway secrets in per-role env files, realm files rendered for `staging.test`, Caddy with internal TLS on ports 18080/18443); `migrate`, `db-roles` and `keycloak-config` exit 0, migrations are at head, role logins and `app_api` timeouts are set, every long-running service is healthy and `/ready` answers 200 through the edge. It found that `app_api` could not read `alembic_version`, so a deployed `/ready` always answered `database_unreachable`: migration `0016` grants it `SELECT` (no role but the owner may change the table). `KEEP_STAGING_STACK=1` keeps the stack after the run. *Image vulnerabilities (T-D-02, markers `docker`, `network`, `slow`):* Trivy (pinned) over the app, Keycloak, Caddy and backup images, critical and high findings with a fix fail; fixes made: OS updates at build time (app, backup), PostgreSQL 16.16 everywhere, the unused `gosu` removed from the backup image, `golang.org/x/net` v0.62.0 in Caddy; one expiring exception (Guava in Keycloak 26.8.2, the newest release) in `deploy/security/trivyignore.yaml`. *Smoke reminder check (T-D-11):* migration `0017` adds the view `reminder_counts(appointment_id, company_id, reminders, pending, sent, cancelled, failed)` (ids and counts only), readable by `app_readonly`, which still cannot read `reminders`. *Staging tests (T-D-07, T-D-08, T-D-11, T-D-14, T-D-16, T-D-17):* marked `staging` (with `docker`, `slow`); they run against real staging when `STAGING_API_URL` is set (`STAGING_AUTH_URL`, `SMOKE_*`, `STAGING_DOCKER_HOST`, `STAGING_LOKI_URL`) and otherwise against the local stack, where a synthetic smoke company and its API key are created in the database and the smoke suite runs in the app image inside the stack's network (Host and SNI kept, the edge's internal CA trusted). The smoke key has scopes `admin`, `booking`, `staff` (the smoke booking is cancelled as staff: client-facing cancels need a client token, BR-07) and `conversation`. T-D-16 also sends a conversation turn with a phone number, an email, a name and a marker sentence and scans every container's logs for phone numbers, emails, JWTs, API keys, client tokens and those values. *Rolling deploy (T-D-12):* `scripts/deploy.sh roll` recreates services one at a time and waits until each is healthy, and an `api` container until its `/ready` answers and the edge has had time to take it back (two passing checks); stopping a container drains it (SIGTERM). Under paced smoke traffic (one booking stream, four readers, below the per-key rate limit even with one API process) rolling `api-1`, `api-2`, both workers and both Keycloak nodes loses no booking and no request. `scripts/deploy.sh release <env> <sha>` runs DEPLOYMENT.md 12's pipeline over SSH (secrets rendered to each host's tmpfs, realms, migrations on the first host, host-by-host roll, smoke suite) and redeploys `PREVIOUS_SHA` on failure; non-secret settings per environment live in `deploy/env/<env>.env`. *Restore drill (T-D-10, marker `drill`):* `scripts/restore_drill.sh` fetches the newest `appointments` dump through the backup image, restores it as `app_owner` into a scratch database on the same server (granting the roles `CONNECT`), upgrades it to head and checks the heads with the release's app image, starts a temporary API on it and runs the smoke suite against it (API checks; the smoke company is part of the restored data), drops the scratch database on every exit path and only after success writes `restore_drill_last_success_timestamp_seconds`; without a backup it fails. *Load (T-P10-02):* k6 (`deploy/load/baseline.js`, `grafana/k6` pinned) through the edge; per synthetic company (`LOAD_COMPANIES`, the planned number; one booking key with admin, booking, staff and one conversation key, so neither hits the per-key limit) reads at 2/s, bookings at the peak-hour rate (20% of 1,000 a day: hold, commit, cancel; a 409 on a hold a concurrent booking took is expected) and 100 sessions sending a message every ~10 s; thresholds are section 13's (reads p95 < 300 ms, commit p95 < 1 s, chat p95 < 3 s) plus < 1% failed requests and > 99% checks. Locally (one company, two minutes, no model) the run measured reads p95 23 ms, commit p95 158 ms, chat p95 1.9 s; the launch run on staging uses the real model route and the planned number of companies.

---

## 16. Traceability: rules → phases

| Rule / flow | Phases (tests) |
| --- | --- |
| BR-01, BR-02, BR-05 | P1 (01–05), P3 (01–07, 11–13) |
| BR-03 | P3 (08), P4 (06) |
| BR-04 | P1 (01–06), P4 (01–04, 09, 16) |
| BR-06 | P3 (10), P5 (01) |
| BR-07 | P4 (10–11) |
| BR-08 | P4 (07) |
| BR-09 | P5 (05–07) |
| BR-10 | P5 (13) |
| BR-11 | P4 (13–14) |
| BR-12 | P5 (02), P7 (10) |
| BR-13 | P8 (13), P9 (05) |
| BR-14 | P4 (03), P6 (04) |
| BR-15 | P4 (08), P6 (02–08) |
| BR-16 | P7 (all) |
| BR-17 | P3 (14–15) |
| BR-18 | P1 (08), P2 (10) |
| Flow A | P8 (05–11) |
| Flow B | P5 (08–13) |
| Flow C | P4 (13–15), P5 (09) |
| Flow D | P7 (all) |
| BR-19 | P2 (25, 29, 32) |
| BR-20 | P2 (27, 30, 31) |
| BR-21 | P2 (43, 44) |
| BR-22 | P2 (18–28) |
| BR-23 | P2 (04, 35–40) |
| BR-24 | P2 (41) |
| Flow E | P2 (29–34, 42) |
| Tenant isolation | P1 (11), P2 (03, 24, 25) |

---

## 17. Out of scope for v1

- Any user interface (admin, staff, client chat widget); they will be built later on this API.
- Payment processing; only payment status reported by the company.
- Recurring appointments.
- Appointments needing two resources at once (doctor and separate cabinet).
- Voice channels.
- Single sign-on with a company's own identity provider (federation per organization) and SCIM user provisioning; Keycloak Organizations supports both later.
- Platform admin access to a tenant's business data (audited support access).
- OAuth client-credentials tokens for API clients; API keys cover v1.
