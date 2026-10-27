#!/bin/bash
# Run by the postgres-init container (compose/compose-core.yaml) on every `up`.
set -euo pipefail

for name in ${ATLAS_DATABASES:?ATLAS_DATABASES is not set}; do
  var="${name^^}_DB_PASSWORD"
  if [ -z "${!var:-}" ]; then
    echo "Error: $var is not set" >&2
    exit 1
  fi

  ROLE_PASSWORD="${!var}" psql -v ON_ERROR_STOP=1 -q -v name="$name" <<'SQL'
\getenv password ROLE_PASSWORD
SELECT format('CREATE ROLE %I LOGIN', :'name')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'name')\gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'name', :'password')\gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'name', :'name')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'name')\gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'name')\gexec
SQL
  echo "Database '$name' is ready."
done
