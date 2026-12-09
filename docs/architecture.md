# Architecture

How the system is built. Behaviour is specified in [`SPEC.md`](../SPEC.md), deployment in
[`DEPLOYMENT.md`](../DEPLOYMENT.md). Start with the [README](../README.md) to run it.

## Overview

```mermaid
flowchart LR
    subgraph callers[Callers]
        people["People<br/>(platform admins, company users)"]
        apiclients["API clients<br/>(apk_ keys)"]
        providers_in["Twilio / Brevo<br/>callbacks"]
    end

    keycloak["Keycloak<br/>realms: platform, customers"]
    edge["Edge<br/>load balancer / Caddy (TLS)"]

    subgraph app["api (FastAPI, src/appointments)"]
        mw["middleware<br/>request id, rate limits, problem+json"]
        auth["auth/<br/>JWT (JWKS) or API key → Principal"]
        routes["api/<br/>thin route handlers + scopes"]
        services["services/<br/>use cases"]
        domain["domain/<br/>pure rules: slots, policies,<br/>appointment state machine"]
        conv["conversation/<br/>LangGraph graph"]
        ports["ports/<br/>Clock, Random, Messaging, Email,<br/>ChatModel, IdentityProvider, Webhooks"]
    end

    worker["worker<br/>reminders, holds, waitlist, sessions,<br/>notifications (outbox), webhooks, retention"]

    subgraph pg["PostgreSQL 16"]
        tenant[("tenant tables<br/>RLS on app.company_id")]
        platform[("platform tables")]
        lg[("schema langgraph<br/>checkpoints")]
    end

    subgraph ext[External services]
        twilio[Twilio WhatsApp/SMS]
        brevo[Brevo email]
        models["Chat models<br/>(model registry)"]
        hooks[Company webhooks]
    end

    langfuse[Langfuse traces]
    prom[Prometheus]

    people -- sign in --> keycloak
    people -- Bearer JWT --> edge
    apiclients -- Bearer apk_… --> edge
    providers_in --> edge
    edge --> mw --> auth --> routes --> services
    auth -. JWKS .-> keycloak
    services --> domain
    services --> conv
    conv --> services
    services --> ports
    conv --> ports
    services -- "app_api (SET LOCAL app.company_id)" --> tenant
    services -- app_platform --> platform
    conv --> lg
    worker -- "app_jobs (SKIP LOCKED)" --> tenant
    worker --> ports
    ports --> twilio & brevo & models & hooks
    ports -- admin API --> keycloak
    conv -. spans .-> langfuse
    prom -. /metrics .-> app & worker
```

Key ideas:

- **One principal per request.** People get access tokens from Keycloak; company admins create
  API keys for their API clients. Both become one `Principal` (type, subject, company, scopes).
  The company always comes from the principal, never from the request.
- **The database protects bookings.** An exclusion constraint, a locking trigger, check
  constraints and row-level security (RLS) prevent double booking and cross-tenant access.
- **Ports and adapters.** Every external system sits behind a port in `src/appointments/ports/`,
  with real adapters in `src/appointments/adapters/` and fakes in `tests/fakes/`.
- **Outbox.** The API queues messages and webhooks in the same transaction as the change that
  causes them; the worker sends them. The API never calls Twilio, Brevo or webhooks inline.
- **Deployed layout** (VMs, managed PostgreSQL, ops VM): `DEPLOYMENT.md` section 3.

## Authentication

Every request sends `Authorization: Bearer <credential>`:

- a credential starting with `apk_` is an **API key** (API clients);
- anything else must be a valid **Keycloak access token** (people), checked as in SPEC.md 10.4.

Signing keys are fetched from `<issuer>/protocol/openid-connect/certs` and cached for 10 minutes.
`GET /v1/me` shows the resolved principal.

Realm exports live in `deploy/keycloak/`: `platform-realm.json`, `customers-realm.json`, and
`test-realm.json` (local and CI only). `tests/deploy/test_realm_lint.py` checks them.

## Database

Alembic migrations (run as the owner, `app_owner`) create the full schema (SPEC.md 11),
row-level security and these roles, all as `NOLOGIN` (DEPLOYMENT.md 7.2):

| Role | Used by | Notes |
| --- | --- | --- |
| `app_api` | API | Subject to row-level security; each request runs `SET LOCAL app.company_id` |
| `app_jobs` | worker, `reencrypt-webhook-secrets` | `BYPASSRLS` |
| `app_platform` | `/v1/platform/*` | Only `companies`, `company_users`, `security_events` |
| `app_readonly` | Grafana, support queries over VPN | `SELECT` on non-personal views only |

Provisioning grants `LOGIN` and passwords outside git, e.g.
`ALTER ROLE app_api LOGIN PASSWORD '…'`. The API must connect as `app_api`, not as the owner,
or row-level security does not apply. LangGraph checkpoints live in the schema `langgraph`.

What each migration does is described in its file under `alembic/versions/`.

## Worker

The worker runs jobs in passes. Each pass handles, in order:

1. waitlist offer timeouts
2. idle conversation sessions
3. expired holds
4. confirmation deadlines
5. reminders
6. the daily agenda (18:00 company time)
7. waitlist entry expiry
8. notifications (with the channel fallback of SPEC.md 9)
9. webhook deliveries
10. retention (SPEC.md 14): once per company per night from 03:00 company time; deletes old
    transcripts, notifications, audit log and security events, anonymises old appointments and
    erases inactive clients.

Jobs claim rows with `FOR UPDATE SKIP LOCKED` (waitlist offers lock their slot first), so
several workers can run at once.

## Provider callbacks

| Endpoint | Verified by |
| --- | --- |
| `POST /v1/inbound/twilio/messages`, `POST /v1/inbound/twilio/status` | `X-Twilio-Signature` over `PUBLIC_BASE_URL` + path |
| `POST /v1/inbound/brevo/events` | `Authorization: Bearer $BREVO_WEBHOOK_TOKEN` |

They answer 204, or 403 when the proof is wrong or the secret is not set. Point Twilio's
messaging webhook and Brevo's transactional webhook at them.

An inbound WhatsApp or SMS message either answers a reminder or waitlist offer, or starts or
continues a conversation in the company where the phone number belongs to a known client (the
most recently active one). Replies go back on the same channel, with quick replies numbered.

## GDPR

- `GET /v1/clients/{id}/export` returns everything held about a client.
- `POST /v1/clients/{id}/erasure` erases a client at once: future appointments are cancelled,
  history is anonymised and personal data deleted. Repeating it returns the same result.

Both need an `admin` user token; API keys get 403.

## Conversation

### API

| Call | What it does |
| --- | --- |
| `POST /v1/sessions` (scope `conversation`) | Starts a booking conversation; returns a `SessionTurn` |
| `POST /v1/sessions/{id}/messages` | Sends `{text}` or `{quick_reply_id}`; returns the next `SessionTurn` |
| `GET /v1/sessions/{id}` (also `staff`) | Returns the transcript |
| `POST /v1/sessions/{id}/close` | Closes the session and releases its holds |

A `SessionTurn` holds the assistant's messages, quick replies (services, resources, slots,
confirm/change, waitlist), slots with fee and time zone, the summary to confirm, and the booked
appointment.

Send `X-Client-Token` when starting a session so a verified client can see and reschedule an
existing appointment. Idle sessions expire after `session_idle_minutes`. Three unrecognised
messages in a row, or reaching the turn limit, hand the session over to staff.

### Graph

The graph (`src/appointments/conversation/graph.py`, SPEC.md 12.1) runs once per client turn
and is checkpointed per session in PostgreSQL (schema `langgraph`):

```mermaid
flowchart TD
    start([START: client turn]) --> route_input{route_input}
    route_input -- "greeting, quick reply,<br/>booking-field answer" --> booking_actions
    route_input -- free text --> detect_language
    route_input -- turn limit reached --> handoff_summary

    detect_language["detect_language<br/>lingua; model: detect_language_fallback"] --> after_detection{pivot language?}
    after_detection -- yes --> translate_pivot["translate_pivot<br/>model: client text → English"]
    after_detection -- no --> understand_message
    translate_pivot --> understand_message

    understand_message["understand_message<br/>model, structured output (SPEC 12.2);<br/>retry once, then escalation model"] --> after_understanding{escalation failed?}
    after_understanding -- yes --> handoff_summary
    after_understanding -- no --> resolve_and_match

    resolve_and_match["resolve_and_match<br/>dateparser in company zone, rapidfuzz;<br/>model: match_service_fallback"] --> route_by_intent{intent}
    route_by_intent -- question --> answer_question["answer_question<br/>model picks a FAQ entry"]
    route_by_intent -- "book / cancel /<br/>reschedule / other" --> booking_actions

    booking_actions["booking_actions<br/>code only: calls booking services<br/>(hold, book, reschedule, waitlist)"] --> after_booking{handoff reason?}
    after_booking -- "3 unrecognised turns" --> handoff_summary
    after_booking -- no --> write_reply

    answer_question --> write_reply
    handoff_summary["handoff_summary<br/>model summary for staff,<br/>inbox item, holds released"] --> write_reply

    write_reply["write_reply<br/>fixed templates (en, ro);<br/>pivot: translate back; other: model"] --> done([END])

    checkpoint[("AsyncPostgresSaver<br/>schema langgraph,<br/>thread = graph_thread_id")]
    done -.-> checkpoint
```

- Each node gets its model from the **model registry** (`/v1/model-registry`: global rows plus
  company overrides, cached 60 s) through `ChatModelFactory`. A node without a registry row has
  no model, and the conversation falls back to an escalation or the fixed texts.
- Model input is masked: fields marked `sensitive` and 6-digit numbers never reach a model.
- Models never write to the database. `booking_actions` calls the same services as the API.
- Replies to reminders and waitlist offers are handled outside the graph (`classify_reply`).

### One turn

```mermaid
sequenceDiagram
    participant C as Client (API or WhatsApp/SMS)
    participant R as api/sessions
    participant S as services/sessions
    participant G as LangGraph graph
    participant DB as PostgreSQL
    participant M as Chat model
    C->>R: POST /v1/sessions/{id}/messages
    R->>S: message(principal.company, text | quick_reply_id)
    S->>DB: lock open session, count turn, record message
    S->>G: ainvoke(state, thread_id)
    loop each node
        G->>M: structured call (masked, no open transaction)
        G->>DB: short tenant transaction via services
    end
    G->>DB: checkpoint (schema langgraph)
    S->>DB: record replies and session status
    S-->>C: SessionTurn (messages, quick replies, slots, summary)
```

## Observability

- **Traces:** with the `LANGFUSE_*` variables set, each conversation turn is one Langfuse trace
  (`conversation_turn`) with a span per graph node. Nodes that called a model record model,
  tokens and cost (prices in `src/appointments/observability/model_prices.json`). No message
  text is sent.
- **Metrics:** the API's `/metrics` and the worker's `/metrics` (on `WORKER_METRICS_PORT`) feed
  the alerts of DEPLOYMENT.md 13.
- **Production ops VM:** `deploy/compose/compose.ops.yml` runs Langfuse, Prometheus,
  Alertmanager, Loki, Grafana, exporters and Alloy, configured from `deploy/observability/`
  (`alerts.yml` with unit tests in `alerts_test.yml`, `prometheus.yml`, `alertmanager.yml`,
  `blackbox.yml`, `loki.yml`, `alloy.alloy`, Grafana provisioning and dashboards).

## Container image

`deploy/docker/app.Dockerfile` builds one image for the api, worker, migrations and CLI:

- runs as a non-root user (uid 10001) with a read-only root filesystem (`--read-only --tmpfs /tmp`);
- uses pinned base images and OCI labels;
- by default runs `uvicorn` with one process and a 30 s graceful shutdown. Scale by running
  more containers, so each container's `/metrics` covers all of it.
