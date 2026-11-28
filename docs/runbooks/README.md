# Runbooks (DEPLOYMENT.md 17)

Each alert of DEPLOYMENT.md 13.2 links one of these in its `runbook` annotation
(`deploy/observability/alerts.yml`; checked by T-D-20).

| Id | Runbook |
| --- | --- |
| R-01 | [First deployment of a new environment](R-01-first-deployment.md) |
| R-02 | [Keycloak bootstrap admin replacement and admin console access](R-02-keycloak-admin-access.md) |
| R-03 | [Normal release, and rollback to a previous image](R-03-release-and-rollback.md) |
| R-04 | [Restore PostgreSQL to a point in time](R-04-point-in-time-restore.md) |
| R-05 | [Full rebuild in another location](R-05-full-rebuild.md) |
| R-06 | [Webhook dead letters and notification failures](R-06-dead-letters-and-notification-failures.md) |
| R-07 | [Secret rotation](R-07-secret-rotation.md) |
| R-08 | [Break-glass access and incident response](R-08-break-glass-and-incidents.md) |
| R-09 | [Keycloak upgrade](R-09-keycloak-upgrade.md) |
| R-10 | [Company suspension, data export and erasure](R-10-suspension-export-erasure.md) |

Conventions: commands run from a checkout of the released commit on the CI runner (or an
admin machine on the WireGuard VPN). `<env>` is `staging` or `production`; `<domain>` its
domain. Nothing here logs or pastes secrets, phone numbers or emails into tickets or chat.
