# R-09 Keycloak upgrade

Alerts: `KeycloakDown`. Related: DEPLOYMENT.md 5.2, 8.

## KeycloakDown

Either node not ready for 5 min, the cluster health check failing (network partition), or
`auth.<domain>` unreachable from outside (probe through the edge).

1. `docker compose ps keycloak` and `logs --since 15m keycloak` on both app VMs.
2. Node ready but cluster unhealthy: check TCP 7800/57800 between the app VMs (firewall,
   DEPLOYMENT.md 4); `jgroups_ping` rows in the `keycloak` database list the members.
3. Both nodes ready but the external probe fails: load balancer rules, certificates, DNS.
4. Database reachable as `keycloak`? Connection pool exhausted (30 per node)?
5. Logins keep working with one node (T-D-17); restart the failed node.

## Patch release (26.x.y → 26.x.z)

1. Read the release notes; bump the `KEYCLOAK_IMAGE` ARG (version and digest) in
   `deploy/docker/keycloak.Dockerfile` (and `compose.dev.yml`), run the tests (T-D-06,
   T-P2-43), merge.
2. The release builds `appointments-keycloak:<version>-<sha>`; staging first.
3. Production: the deploy rolls node by node (app-vm-1, then app-vm-2); each node must be
   ready before the next.

## Minor or major release

1. Read the migration guide; check `keycloak-config-cli` has a matching release (its tag
   names the Keycloak version) and bump it too.
2. Upgrade staging, run the smoke suite and T-D-17; keep it there for a few days.
3. If the database schema changes: plan a short maintenance window (both nodes stop, the
   first new node migrates the schema, then the second starts). Take a backup first (R-04).
4. Check the realm lint (T-P2-44) and admin API scopes still work (platform onboarding,
   user invitations).
