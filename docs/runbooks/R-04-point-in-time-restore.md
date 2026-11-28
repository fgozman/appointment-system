# R-04 Restore PostgreSQL to a point in time

Alerts: `DbConnections`, `DbReplicationLag`, `BackupMissing`. Related: DEPLOYMENT.md 7, 14.
Targets: RPO 5 min, RTO 1 h.

## BackupMissing

- `backup_last_success_timestamp_seconds{kind="logical"}` older than 26 h: on ops-vm,
  `docker compose -f deploy/compose/compose.ops.yml logs backup` (JSON lines; no secrets).
  Run one now: `docker compose -f deploy/compose/compose.ops.yml run --rm backup once`.
  Typical causes: object storage credentials (R-07), database password changed, disk full.
- `kind="base"` missing (production): the provider's base backup check
  (`BASE_BACKUP_TIMESTAMP_CMD`) failed, or the provider has no recent base backup — open a
  provider ticket.
- WAL archive gap > 10 min: provider incident; check the provider status page.

## DbConnections / DbReplicationLag

- Connections > 80 %: Grafana PostgreSQL dashboard by role. Pools: api 10 per container,
  worker 5, Keycloak 30 per node (DEPLOYMENT.md 7.3). A leak shows as one role growing;
  restart that service (rolling). Sustained growth: add PgBouncer (DEPLOYMENT.md 15).
- Standby lag > 60 s: provider incident or heavy write load; failover is the provider's.

## Point-in-time restore (managed PITR)

1. Decide the target time (UTC) just before the damage; record it in the incident.
2. Stop writes: on both app VMs `docker compose -f deploy/compose/compose.app.yml stop worker api`
   (the load balancer then returns 503 for `api`).
3. In the provider console restore the cluster to the target time into a **new** instance.
4. Run the restore check against it: `scripts/restore_drill.sh --database-url <new owner URL> --skip-restore`
   (migrations at head, smoke checks).
5. Point the secrets (`DATABASE_URL`, `PLATFORM_DATABASE_URL`, Keycloak `KC_DB_URL`) to the
   new instance (SOPS), redeploy (R-03). Keep the old instance until the incident is closed.

## Restore from a logical dump (no PITR available)

1. `docker compose -f deploy/compose/compose.ops.yml run --rm backup latest appointments`
   shows the newest dump; `... run --rm -v /tmp/restore:/out backup fetch appointments /out/a.dump`.
2. `pg_restore --no-owner --role=app_owner --dbname=<empty database> /tmp/restore/a.dump`,
   then `provision_roles.sh` and the restore check as above.

The monthly drill (`drill.yml`, T-D-10) exercises this path automatically.
