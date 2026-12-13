#!/usr/bin/env bash
# Idempotent, re-runnable Postgres role bootstrap (spec 5.1, D15, D17, D19).
#
# This script is the only place the application roles are created or altered.
# It creates each role if it is missing, then enforces its attributes and sets
# its password from the environment. Running it again changes nothing except
# the passwords, which are always reset to the current environment values.
#
# Required environment (sourced from the git-ignored .env, never hard-coded):
#   MIGRATOR_PASSWORD, APP_WRITER_PASSWORD, INGEST_WRITER_PASSWORD,
#   DBT_TRANSFORMER_PASSWORD, MCP_READER_PASSWORD
# Connection (defaults match the official postgres image, local socket):
#   POSTGRES_USER (superuser, default: postgres), POSTGRES_DB (default: POSTGRES_USER)
#
# Usage:
#   - First init: run by 00-init.sh from /docker-entrypoint-initdb.d.
#   - Later, to apply role changes or rotate passwords on an existing volume:
#       docker compose exec db /opt/heron/postgres/bootstrap-roles.sh
#
# Secret handling: passwords never appear on a command line or in output.
# psql reads them from the environment with \getenv into psql variables and
# quotes them with :'var'. The session disables statement logging so the
# server log never records an ALTER ROLE ... PASSWORD statement.
# Do not add `set -x` to this script.

set -Eeuo pipefail

readonly ROLE_ENV_PAIRS=(
  "migrator:MIGRATOR_PASSWORD"
  "app_writer:APP_WRITER_PASSWORD"
  "ingest_writer:INGEST_WRITER_PASSWORD"
  "dbt_transformer:DBT_TRANSFORMER_PASSWORD"
  "mcp_reader:MCP_READER_PASSWORD"
)

log() { printf 'bootstrap-roles: %s\n' "$*"; }
fail() {
  printf 'bootstrap-roles: ERROR: %s\n' "$*" >&2
  exit 1
}

# Validate every password variable before touching the database.
# Report only the variable name, never its value.
missing=()
for pair in "${ROLE_ENV_PAIRS[@]}"; do
  var="${pair#*:}"
  value="${!var:-}"
  if [[ -z "$value" ]]; then
    missing+=("$var (missing or empty)")
  elif [[ "$value" == "change-me" ]]; then
    missing+=("$var (still the change-me placeholder)")
  fi
done
unset value
if ((${#missing[@]} > 0)); then
  for item in "${missing[@]}"; do
    printf 'bootstrap-roles: ERROR: required variable %s\n' "$item" >&2
  done
  fail "set the variables above in .env and run again"
fi

db_user="${POSTGRES_USER:-postgres}"
db_name="${POSTGRES_DB:-$db_user}"

# Build the psql script. Role and variable names are fixed constants above;
# no secret value is ever written into this text.
build_sql() {
  cat <<'SQL'
\set VERBOSITY terse
-- Keep the password statements out of the server log.
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_error_statement = 'panic';
SET password_encryption = 'scram-sha-256';

DO $guard$
BEGIN
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RAISE EXCEPTION 'bootstrap-roles must run as a superuser';
    END IF;
    IF current_user IN ('migrator', 'app_writer', 'ingest_writer', 'dbt_transformer', 'mcp_reader') THEN
        RAISE EXCEPTION 'bootstrap-roles must not run as an application role';
    END IF;
END
$guard$;
SQL

  local pair role var
  for pair in "${ROLE_ENV_PAIRS[@]}"; do
    role="${pair%%:*}"
    var="${pair#*:}"
    cat <<SQL

SELECT format('CREATE ROLE %I', '${role}')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${role}') \\gexec
\\getenv role_password ${var}
ALTER ROLE ${role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT
    PASSWORD :'role_password';
\\unset role_password
\\echo bootstrap-roles: ensured role ${role}
SQL
  done

  cat <<'SQL'

-- mcp_reader hardening (spec 5.1).
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '15s';
\echo bootstrap-roles: applied mcp_reader read-only and statement_timeout settings
SQL
}

log "applying roles in database ${db_name} as ${db_user}"
build_sql | psql -X -q --no-password --single-transaction \
  -v ON_ERROR_STOP=1 \
  -U "$db_user" -d "$db_name" \
  || fail "psql failed; no role changes were committed"
log "done"
