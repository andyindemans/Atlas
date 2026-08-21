#!/bin/bash
MASTER_CONTEXT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/Atlas"

SCRIPT_DIR="./scripts"

cat <<'BANNER'

    ╔═══════════════════════════════════════════════════════╗
    ║                                                       ║
    ║      █████╗ ████████╗██╗      █████╗ ███████╗         ║
    ║     ██╔══██╗╚══██╔══╝██║     ██╔══██╗██╔════╝         ║
    ║     ███████║   ██║   ██║     ███████║███████╗         ║
    ║     ██╔══██║   ██║   ██║     ██╔══██║╚════██║         ║
    ║     ██║  ██║   ██║   ███████╗██║  ██║███████║         ║
    ║     ╚═╝  ╚═╝   ╚═╝   ╚══════╝╚═╝  ╚═╝╚══════╝         ║
    ║                                                       ║
    ║              Initializing environment...              ║
    ║                                                       ║
    ╚═══════════════════════════════════════════════════════╝

BANNER

sleep 3

for script in "$SCRIPT_DIR"/*; do
  script_name="$(basename "$script")"

  if [[ "$script_name" =~ ^10[0-9]- || "$script_name" =~ ^99[0-9]- ]]; then
    # Skipping script (excluded by naming pattern)
    continue
  fi

  if [[ ! -x "$script" ]]; then
    chmod +x "$script"
  fi

  echo "------------------------------------------------------------"
  echo ""
  echo "Executing script ${script_name}..."
  echo ""
  sleep 1
  "$script" "$MASTER_CONTEXT"
done

