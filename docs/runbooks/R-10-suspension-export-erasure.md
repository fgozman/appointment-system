# R-10 Suspending a company at the platform level and data export/erasure requests

Related: SPEC BR-19, BR-20, section 14; T-P9-04.

## Suspend / reactivate a company

Reasons: unpaid contract, abuse, the company's own request.

1. Platform admin (platform realm, MFA):
   `POST /v1/platform/companies/{id}/suspend` `{"reason": "<short reason>"}`.
2. Effect (BR-20): the company's users and API keys are refused with
   `company_suspended`; no messages are sent; nothing is deleted, retention still applies.
3. Reactivate: `POST /v1/platform/companies/{id}/reactivate`.
4. `GET /v1/platform/security-events?company_id=<id>` records both.

Platform admins never read a company's business data (SPEC 17).

## Data subject requests (export, erasure)

The company is the controller: requests go to the company, whose admin runs them with a
user token (API keys are refused, BR-23):

- Export: `GET /v1/clients/{id}/export` — everything held about the client.
- Erasure: `POST /v1/clients/{id}/erasure` — immediate, idempotent (a repeat returns the
  same summary).

If a client contacts the platform directly, forward the request to the company (do not
act on it) and tell the client who the controller is.

## Company leaves the platform

1. The company exports what it needs (its admins, through the API).
2. Suspend it; after the contractual period delete its data: erase every client
   (erasure endpoint, by the company or with its written instruction), then remove the
   company rows with a reviewed SQL script as `app_owner` in a maintenance window.
3. Backups age out within 30 days (DEPLOYMENT.md 14).
