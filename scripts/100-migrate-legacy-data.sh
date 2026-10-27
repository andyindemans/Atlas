#!/bin/bash
# One-off: copies the calendar, tasks, overview and planner data from their old
# SQLite .db files into PostgreSQL, using the data-migration service. Not run by
# start.sh (its 10x- prefix is skipped there); use ./migrate.sh.
#
# Arguments after the first are passed to the migration:
#   --dry-run     do the whole copy, then roll it back
#   --overwrite   replace data that is already in PostgreSQL
#   <service>...  only migrate these (calendar, tasks, overview, planner)

MASTER_CONTEXT="$(dirname "$1")"
MASTER_ENV_FILE="$MASTER_CONTEXT/.env"
MASTER_COMPOSE_FILE="$MASTER_CONTEXT/docker-compose.yaml"
STORAGE_ENV_FILE="$(dirname "$0")/.env"

# PostgreSQL's data directory must exist with APP_UID ownership before its
# first start, which may well be this one.
"$(dirname "$0")/001-create-storage-directories.sh" "$1" || exit 1
shift

{ cat "$MASTER_ENV_FILE"; echo; cat "$STORAGE_ENV_FILE"; } > "$MASTER_CONTEXT/compose/.env"

ENV_FILE="$MASTER_CONTEXT/compose/.env"

# Nothing may write to the old files or the new databases during the copy.
docker-compose -f "$MASTER_COMPOSE_FILE" --env-file "$ENV_FILE" stop calendar tasks overview planner

docker-compose -f "$MASTER_COMPOSE_FILE" --env-file "$ENV_FILE" --profile migration \
  run --rm --build data-migration "$@"
STATUS=$?

rm "$ENV_FILE"

if [ "$STATUS" -eq 0 ]; then
  echo "Start the services again with ./start.sh"
fi
exit "$STATUS"
