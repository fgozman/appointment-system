# R-05 Full rebuild in another location

Related: DEPLOYMENT.md 14 (full region loss). Target RTO for this scenario: one working day.

1. Choose another EU region/zone of the same provider (or another EU provider; the
   compose files are provider-independent).
2. Follow R-01 sections 1–3 in the new location (infrastructure, databases, secrets). The
   SOPS files and age keys come from git and the offline copies.
3. Restore data from the backup bucket in the second zone: PITR backups if the provider
   can restore cross-region, else the newest logical dumps (R-04, last section) for
   `appointments` and `keycloak`.
4. Images: pull the last good `<sha>` from the registry (if the registry was lost, rebuild
   from git at that commit with `release.yml`).
5. Deploy: `scripts/deploy.sh release <env> <sha>`; run the smoke suite.
6. Switch DNS for `api.<domain>` and `auth.<domain>` to the new load balancer (TTL 300 s).
7. Langfuse traces and metrics history are not restored unless the ClickHouse backup is
   reachable; bookings do not depend on them.
8. Tell the companies (controllers) about the incident window if data was lost (RPO).
