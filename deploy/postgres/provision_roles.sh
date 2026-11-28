#!/bin/sh
# Logins for the roles migrations create NOLOGIN (DEPLOYMENT.md 7.2, 7.3; runbook R-01 2.3).
# Idempotent: rerun after a password rotation (R-07). Connects with the libpq variables
# (PGHOST, PGUSER, PGPASSWORD, PGDATABASE, PGSSLMODE) as a role allowed to alter them (the
# provider's admin; staging: the container superuser). Each <ROLE>_PASSWORD that is set
# gives that role LOGIN with the password; app_api also gets its timeouts. psql reads the
# passwords from the environment itself (\getenv), never from a command line or stdin text.
set -eu
{
  for role in app_api app_jobs app_platform app_readonly; do
    var=$(echo "$role" | tr '[:lower:]' '[:upper:]')_PASSWORD
    eval "value=\${$var:-}"
    [ -n "$value" ] || continue
    printf "\\\\getenv %s_pw %s\n" "$role" "$var"
    printf "ALTER ROLE %s LOGIN PASSWORD :'%s_pw';\n" "$role" "$role"
  done
  echo "ALTER ROLE app_api SET statement_timeout = '30s';"
  echo "ALTER ROLE app_api SET idle_in_transaction_session_timeout = '60s';"
} | psql -v ON_ERROR_STOP=1 --quiet --no-psqlrc
echo "database role logins provisioned"
