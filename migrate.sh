#!/bin/bash
MASTER_CONTEXT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/Atlas"

SCRIPT="./scripts/100-migrate-legacy-data.sh"

if [[ -x "$SCRIPT" ]]; then
  echo "Migrating the SQLite data of calendar, tasks, overview and planner to PostgreSQL..."
  "$SCRIPT" "$MASTER_CONTEXT" "$@"
else
  echo "Error: $SCRIPT does not exist or is not executable"
  exit 1
fi
