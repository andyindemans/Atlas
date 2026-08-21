#!/bin/bash
MASTER_CONTEXT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/Atlas"

SCRIPT="./scripts/998-update-and-build-services.sh"

if [[ -x "$SCRIPT" ]]; then
  echo "Updating services..."
  "$SCRIPT" "$MASTER_CONTEXT"
else
  echo "Error: $SCRIPT does not exist or is not executable"
  exit 1
fi