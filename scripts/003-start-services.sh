#!/bin/bash

MASTER_CONTEXT="$(dirname "$1")"
MASTER_COMPOSE_FILE="$MASTER_CONTEXT/docker-compose.yaml"
ENV_FILE="$MASTER_CONTEXT/compose/.env"

# Containers of services removed from the compose files (e.g. actual-budget)
# would otherwise keep running and stay routable through Traefik.
docker-compose -f $MASTER_COMPOSE_FILE --env-file $ENV_FILE up -d --remove-orphans

rm $ENV_FILE