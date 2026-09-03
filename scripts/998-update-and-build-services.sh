#!/bin/bash

MASTER_CONTEXT="$(dirname "$1")"
MASTER_ENV_FILE="$MASTER_CONTEXT/.env"
MASTER_COMPOSE_FILE="$MASTER_CONTEXT/docker-compose.yaml"
STORAGE_ENV_FILE="$(dirname "$0")/.env"

cat $MASTER_ENV_FILE $STORAGE_ENV_FILE > $MASTER_CONTEXT/compose/.env

ENV_FILE="$MASTER_CONTEXT/compose/.env"

# Services built from ../services have no registry image; skip their pull.
docker-compose -f $MASTER_COMPOSE_FILE --env-file $ENV_FILE pull --ignore-pull-failures
docker-compose -f $MASTER_COMPOSE_FILE --env-file $ENV_FILE build --no-cache

rm $ENV_FILE