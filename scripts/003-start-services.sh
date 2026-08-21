#!/bin/bash

MASTER_CONTEXT="$(dirname "$1")"
MASTER_COMPOSE_FILE="$MASTER_CONTEXT/docker-compose.yaml"
ENV_FILE="$MASTER_CONTEXT/compose/.env"

docker-compose -f $MASTER_COMPOSE_FILE --env-file $ENV_FILE up -d

rm $ENV_FILE