#!/bin/bash

MASTER_CONTEXT="$(dirname "$1")"
MASTER_ENV_FILE="$MASTER_CONTEXT/.env"
STORAGE_ENV_FILE="$(dirname "$0")/.env"

{ cat "$MASTER_ENV_FILE"; echo; cat "$STORAGE_ENV_FILE"; } > "$MASTER_CONTEXT/compose/.env"