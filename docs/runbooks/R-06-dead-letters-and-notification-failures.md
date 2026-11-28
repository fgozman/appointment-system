# R-06 Webhook dead letters and notification failures

Alerts: `JobLag`, `NotificationFailures`, `WebhookDeadLetters`, `ModelErrors`. Related: SPEC 9.

## WebhookDeadLetters

A company's endpoint failed every retry. The data belongs to the company; the platform
does not read payloads.

1. Grafana "Worker" dashboard: which company/endpoint ids (ids only).
2. Tell the company's admin (inbox email): their endpoint returned errors.
3. Once fixed, the company (or an admin with their consent) retries:
   `GET /v1/webhook-deliveries?status=dead`, then `POST /v1/webhook-deliveries/{id}/retry`
   (same event id, so the receiver can de-duplicate).

## NotificationFailures

Failed sends > 5 % per channel for 15 min.

1. Check provider status (Twilio, Brevo).
2. Worker logs: `docker compose logs worker | grep '"level": "WARNING"'` — error classes
   and ids only.
3. Credentials expired or rotated → R-07. WhatsApp templates rejected → the company must
   approve them with Twilio; fallback channels still send (SPEC 9).
4. Brevo bounces are per address and count as failed: no action unless the rate is high.

## JobLag

Due reminders or waitlist offers older than 2 min.

1. `docker compose ps worker` on both app VMs: healthy? Restart a stuck one.
2. Grafana: `appointments_worker_failures_total` by job; logs of the failing job.
3. Database locks: long transactions (`pg_stat_activity`, as `app_readonly`).
4. Sustained load: add a worker container (jobs use `SKIP LOCKED`, DEPLOYMENT.md 15).

## ModelErrors

Model call failures > 5 % or escalations doubled. Conversations degrade, bookings work.

1. Provider status (Bedrock/Vertex region, Mistral, Ollama host).
2. `GET /v1/model-registry` of affected companies: a model that was retired?
3. Switch the global or company assignment to the fallback model (`PUT /v1/model-registry/{node}`);
   never to the direct Anthropic API in production (refused, T-D-19).
