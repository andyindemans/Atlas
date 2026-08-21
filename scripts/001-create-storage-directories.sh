#!/bin/bash

# Load environment variables from .env file if it exists
ENV_FILE="$(dirname "$0")/.env"
[ -f "$ENV_FILE" ] && export $(grep -v '^#' "$ENV_FILE" | xargs) || echo "Warning: .env file not found at $ENV_FILE"

# Function to create a directory and set permissions
setup_dir() {
  local DIR_PATH=$1
  local USER_GROUP=$2

  if [ -d "$DIR_PATH" ]; then
    echo "Directory $DIR_PATH already exists. Skipping creation."
  else
    echo "Directory $DIR_PATH does not exist. Creating..."
    sudo mkdir -p "$DIR_PATH" && echo "Directory $DIR_PATH created."
    sudo chmod -R 755 "$DIR_PATH"
    sudo chown -R "$USER_GROUP" "$DIR_PATH"
    echo "Permissions set for $DIR_PATH with ownership $USER_GROUP"
  fi
}

# List of directories and their respective ownerships
declare -A DIRS=(
  ["$PAPERLESS_DATA_DIR"]="${APP_UID}:${APP_UID}"
  ["$PAPERLESS_MEDIA_DIR"]="${APP_UID}:${APP_UID}"
  ["$PAPERLESS_CONSUME_DIR"]="${APP_UID}:${APP_UID}"
  ["$STIRLING_CONFIGS_DIR"]="${APP_UID}:${APP_UID}"
  ["$STIRLING_PAPERLESS_WATCHED_DIR"]="${APP_UID}:${APP_UID}"
  ["$STIRLING_PAPERLESS_WATCHED_DIR/input"]="${APP_UID}:${APP_UID}"
  ["$STIRLING_PAPERLESS_WATCHED_DIR/output"]="${APP_UID}:${APP_UID}"
)

# Loop through directories and set them up
for DIR in "${!DIRS[@]}"; do
  setup_dir "$DIR" "${DIRS[$DIR]}"
done

# Verify directory creation and permissions
echo "Verifying directories:"
for DIR in "${!DIRS[@]}"; do
  ls -ld "$DIR"
done