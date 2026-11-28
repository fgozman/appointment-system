# R-07 Secret rotation

Related: DEPLOYMENT.md 6.3. Rotate every secret at least yearly, and at once after a
suspected exposure. Each secret has an owner (the platform operations team unless noted).

General procedure: edit `deploy/secrets/<env>.sops.yaml` with `sops`, open a pull request,
merge, release (R-03). Never paste a secret into a ticket or chat.

| Secret | Steps |
| --- | --- |
| Database role passwords (`app_api`, `app_jobs`, `app_platform`, `app_readonly`) | Put the new password in the `db_roles` map and in the matching URL (`api`, `worker`, `ops`); run `provision_roles.sh` (it sets the new password), deploy at once. Connections made before keep working until the rolling restart. |
| `app_owner`, `keycloak`, `langfuse` users | Change the password in the provider console, update `migrate`, `keycloak` (`KC_DB_PASSWORD`), `ops` maps, deploy. |
| Keycloak `appointments-admin` client secret | Regenerate in each realm (console over VPN, R-02), update `KEYCLOAK_ADMIN_CLIENT_SECRET` in `api`, deploy. Platform onboarding calls fail between the two steps; do it in a quiet hour. |
| Keycloak `langfuse` client secret | Regenerate in the platform realm, update `AUTH_KEYCLOAK_CLIENT_SECRET` in `ops`, restart `langfuse-web`. |
| Twilio auth token | Create a secondary token in Twilio, update `TWILIO_AUTH_TOKEN`, deploy, promote the secondary token in Twilio (the old one stops). Inbound callbacks signed with the old token fail during the switch and are retried by Twilio. |
| Brevo API key, SMTP keys, webhook token | Create a new key in Brevo, update `BREVO_API_KEY` / Keycloak SMTP / `BREVO_WEBHOOK_TOKEN`, deploy, delete the old key (for the webhook token update the Brevo webhook URL settings at the same time). |
| Model provider credentials | Bedrock: rotate the IAM access key (or role); Vertex: new service account key; Mistral: new key. Update, deploy, revoke the old one. |
| `WEBHOOK_SECRET_ENCRYPTION_KEY` | See below (no downtime). |
| Object storage / rclone crypt keys | New S3 access key: update `backup` and `ops`, restart, revoke the old one. Never change the rclone crypt password of existing dumps: add a new crypt remote for new dumps and keep the old password until the old dumps age out (14 days). |
| Langfuse API keys (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`) | New key pair in the Langfuse project, update `api`, deploy, delete the old pair. |
| age keys | Generate a new age key per target, `sops updatekeys` every file with the new recipients, deploy, then remove the old key from VMs and CI; update the offline copies. |

## Webhook encryption key (no downtime)

1. Generate a new key: `openssl rand -base64 32`.
2. In `common`: set `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS` to the current key and
   `WEBHOOK_SECRET_ENCRYPTION_KEY` to the new one. Deploy: new secrets are encrypted with
   the new key; both keys decrypt.
3. On app-vm-1: `docker compose -f deploy/compose/compose.app.yml run --rm worker appointments reencrypt-webhook-secrets`
   (app_jobs; one transaction; prints only a count; a second run prints 0).
4. Remove `WEBHOOK_SECRET_ENCRYPTION_KEY_PREVIOUS`, deploy.

Signing secrets themselves (`whsec_…`) belong to the companies; they rotate them by
creating a new endpoint.
