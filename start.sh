#!/bin/bash
MASTER_CONTEXT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/Atlas"

SCRIPT_DIR="./scripts"

for script in "$SCRIPT_DIR"/*; do
  script_name="$(basename "$script")"

  if [[ "$script_name" =~ ^10[0-9]- || "$script_name" =~ ^99[0-9]- ]]; then
    # Skipping script (excluded by naming pattern)
    continue
  fi

  if [[ -x "$script" ]]; then
    echo "Running: $script"
    "$script" "$MASTER_CONTEXT"
  else
    echo "Skipping: $script (not executable)"
  fi
done