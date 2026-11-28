#!/bin/sh
# Staging only, first start of the PostgreSQL container (docker-entrypoint-initdb.d):
# what the provider's admin creates on the managed cluster in production (runbook R-01 2.1).
#   app_owner: owns `appointments`, runs migrations; CREATEROLE and BYPASSRLS so migration
#              0002 can create app_api, app_jobs (BYPASSRLS), app_platform, app_readonly.
#   keycloak:  owns the `keycloak` database, nothing else.
# Passwords come from postgres.env (APP_OWNER_PASSWORD, KEYCLOAK_DB_PASSWORD); passed as psql
# variables on stdin, never on a command line.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v owner_pw="$APP_OWNER_PASSWORD" -v keycloak_pw="$KEYCLOAK_DB_PASSWORD" <<'SQL'
CREATE ROLE app_owner LOGIN CREATEROLE BYPASSRLS PASSWORD :'owner_pw';
ALTER DATABASE appointments OWNER TO app_owner;
CREATE ROLE keycloak LOGIN PASSWORD :'keycloak_pw';
CREATE DATABASE keycloak OWNER keycloak;
REVOKE ALL ON DATABASE keycloak FROM PUBLIC;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname appointments <<'SQL'
ALTER SCHEMA public OWNER TO app_owner;
SQL
