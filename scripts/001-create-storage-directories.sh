#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -n "${1:-}" ]; then
  PROJECT_ROOT="$(cd "$(dirname "$1")" && pwd)"
else
  PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
fi

ENV_FILE="$SCRIPT_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
  echo "Error: .env file not found at $ENV_FILE" >&2
  exit 1
fi
set -a
. "$ENV_FILE"
set +a

for VAR in PAPERLESS_DATA_DIR PAPERLESS_MEDIA_DIR PAPERLESS_CONSUME_DIR OLLAMA_DATA_DIR ACTUAL_DATA_DIR APP_UID APP_GID; do
  if [ -z "${!VAR:-}" ]; then
    echo "Error: $VAR is not set in $ENV_FILE" >&2
    exit 1
  fi
done

# Function to create a directory and set permissions
setup_dir() {
  local REL_PATH=$1
  local USER_GROUP=$2
  local DIR_PATH

  case "$REL_PATH" in
    /*) DIR_PATH="$REL_PATH" ;;
    *)  DIR_PATH="$PROJECT_ROOT/${REL_PATH#./}" ;;
  esac

  if [ -d "$DIR_PATH" ]; then
    echo "Directory $DIR_PATH already exists. Skipping creation."
  else
    echo "Directory $DIR_PATH does not exist. Creating..."
    sudo mkdir -p "$DIR_PATH" && echo "Directory $DIR_PATH created."
  fi

  sudo chmod -R 755 "$DIR_PATH"
  sudo chown -R "$USER_GROUP" "$DIR_PATH"
  echo "Permissions set for $DIR_PATH with ownership $USER_GROUP"
}

# Ownership must match USERMAP_UID/USERMAP_GID in compose/compose-documents.yaml
OWNERSHIP="${APP_UID}:${APP_GID}"

DIRS=(
  "$PAPERLESS_DATA_DIR"
  "$PAPERLESS_MEDIA_DIR"
  "$PAPERLESS_CONSUME_DIR"
  "$OLLAMA_DATA_DIR"
  "$ACTUAL_DATA_DIR"
)

# Loop through directories and set them up
for DIR in "${DIRS[@]}"; do
  setup_dir "$DIR" "$OWNERSHIP"
done

# Verify directory creation and permissions
echo "Verifying directories:"
for DIR in "${DIRS[@]}"; do
  case "$DIR" in
    /*) ls -ld "$DIR" ;;
    *)  ls -ld "$PROJECT_ROOT/${DIR#./}" ;;
  esac
done
