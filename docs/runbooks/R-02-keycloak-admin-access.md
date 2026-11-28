# R-02 Keycloak bootstrap admin replacement and admin console access

Related: DEPLOYMENT.md 6.2, 8.

The admin console is reachable only over the VPN: `/admin/*` is blocked at the edge.
Connect to WireGuard, then open `http://<app-vm private address>:8080/admin/`.

## Replace the bootstrap admin (first deployment, once)

1. Sign in with the temporary bootstrap admin from `keycloak.env`.
2. In the `master` realm create one named admin per person (`admin` role), require
   OTP (Authentication → Required actions: Configure OTP, default action on).
3. Sign in as the named admin, enrol OTP, confirm access.
4. Delete the bootstrap admin user.
5. Remove `KC_BOOTSTRAP_ADMIN_USERNAME` and `KC_BOOTSTRAP_ADMIN_PASSWORD` from the
   `keycloak` map in `deploy/secrets/<env>.sops.yaml`; redeploy (R-03).
6. `keycloak-config-cli` authenticates with a master-realm service client
   (`KEYCLOAK_GRANTTYPE=client_credentials`, `KEYCLOAK_CLIENTID`, `KEYCLOAK_CLIENTSECRET`
   in the `keycloak_config` map), not with a person's account.

## Changes in the console

Realm settings live in git. Export any change you make in the console back to
`deploy/keycloak/*-realm.json` in a pull request: the next deploy reverts drift (T-D-06).
Users are never managed through the files.

## Lost access

If no named admin can sign in: break-glass (R-08) — set a temporary bootstrap admin in
the `keycloak` env file, restart one node, then repeat the replacement above.
