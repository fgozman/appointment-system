# R-08 Break-glass access and incident response

Alerts: `ApiDown`, `ApiErrorRate`, `ApiLatency`, `KeycloakLoginErrors`, `DiskSpace`.
Related: DEPLOYMENT.md 16; SPEC 13, 14.

## Incident basics

1. Acknowledge the alert, open an incident note (time line in UTC; ids only, never personal
   data or secrets).
2. Severity: bookings failing for everyone = SEV1; one company or one channel = SEV2.
3. Communicate in the on-call channel every 30 min until resolved.
4. Afterwards: a short review with causes and follow-up issues.

## ApiDown / ApiErrorRate / ApiLatency

1. Was there a release in the last hour? Roll back (R-03).
2. `docker compose ps` on both app VMs; `docker compose logs --since 15m api` (JSON, request
   ids); a container restarting repeatedly → look at the first error.
3. Database: `/ready` reasons `database_unreachable` / `migrations_behind`; provider status.
4. Latency on availability routes: database CPU, slow queries (`pg_stat_statements`).
5. Capacity: add an `api` container or VM (DEPLOYMENT.md 15).

## KeycloakLoginErrors

A spike of failed logins: credential stuffing or a broken client. Check the realm's events
(console over VPN) by client and IP range; block abusive ranges at the load balancer;
brute-force detection is on in the realms.

## DiskSpace

Find the volume (`df -h`); usual suspects: Docker images (`docker image prune` of unused
tagged releases older than the last three), container logs (rotated at 5 × 20 MB), Loki or
Prometheus volumes on ops-vm (retention 30 days; grow the volume).

## Break-glass access

When the VPN or SSO is unavailable during an incident:

1. Two people agree and record the reason in the incident note.
2. Use the provider console's serial/VNC access to the VM (provider MFA account), or
   temporarily open SSH from one fixed IP in the provider firewall.
3. Every command is recorded (`script` session saved to the incident).
4. Close the temporary access and rotate any credential used (R-07) when done.

## Leaked API key

1. The company admin (or a platform admin on their behalf) revokes it at once:
   `DELETE /v1/api-keys/{id}`; or rotates with no grace: `POST /v1/api-keys/{id}/rotate`
   `{"grace_hours": 0}`.
2. Review `GET /v1/security-events` for the key's use since the leak (ids, IPs, times).
3. If client data may have been read, the company is the controller and decides on GDPR
   breach notification (72 h); the platform supports with the security events.
4. Find how it leaked (repository, logs, client app) and fix that.

## Leaked platform secret

Rotate it (R-07) first, then investigate. A leaked age key means every SOPS secret of that
environment is rotated.
