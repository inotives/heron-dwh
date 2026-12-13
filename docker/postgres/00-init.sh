#!/usr/bin/env bash
# First-boot wrapper for /docker-entrypoint-initdb.d (spec 5.1, D15, D19).
#
# The postgres image runs this once, when the data volume is first created.
# It runs bootstrap-roles.sh (roles and passwords from the environment), then
# init-roles.sql (schemas, grants, default privileges), with ON_ERROR_STOP=1.
#
# Expected mounts (read-only):
#   ./docker/postgres          -> /opt/heron/postgres
#   ./docker/postgres/00-init.sh -> /docker-entrypoint-initdb.d/00-init.sh
# Only this wrapper goes in /docker-entrypoint-initdb.d, so the entrypoint does
# not also run bootstrap-roles.sh or init-roles.sql on its own.
# HERON_PG_SCRIPTS_DIR overrides the scripts directory.

set -Eeuo pipefail

scripts_dir="${HERON_PG_SCRIPTS_DIR:-/opt/heron/postgres}"
db_user="${POSTGRES_USER:-postgres}"
db_name="${POSTGRES_DB:-$db_user}"

for f in bootstrap-roles.sh init-roles.sql; do
  if [[ ! -r "$scripts_dir/$f" ]]; then
    printf '00-init: ERROR: %s not found in %s\n' "$f" "$scripts_dir" >&2
    exit 1
  fi
done

bash "$scripts_dir/bootstrap-roles.sh"

printf '00-init: applying init-roles.sql in database %s\n' "$db_name"
psql -X -q --no-password --single-transaction \
  -v ON_ERROR_STOP=1 \
  -U "$db_user" -d "$db_name" \
  -f "$scripts_dir/init-roles.sql"
printf '00-init: done\n'
