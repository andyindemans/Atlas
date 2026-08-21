#!/bin/bash

MASTER_CONTEXT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/Atlas"

SCRIPT="./scripts/999-stop-services.sh"

if [[ -x "$SCRIPT" ]]; then
  echo "Stopping services..."
  "$SCRIPT" "$MASTER_CONTEXT"
else
  echo "Error: $SCRIPT does not exist or is not executable"
  exit 1
fi