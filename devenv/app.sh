#!/usr/bin/env bash

set -euo pipefail

COMMAND=${1:-}
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
APP_FILE="${SCRIPT_DIR}/app.yaml"

function detectComposeCmd() {
  # Prefer the modern plugin command.
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    echo "docker compose"
    return 0
  fi

  # Fallback for legacy Docker Compose v1.
  if command -v docker-compose >/dev/null 2>&1; then
    echo "docker-compose"
    return 0
  fi

  echo ""
}

# Print the usage message
function printHelp() {
  echo "Run/Stop the app"
  echo
  echo "Usage: "
  echo "  ./app.sh COMMAND"
  echo
  echo "Commands:"
  echo "  up        Run the app"
  echo "  down      Stop the app"
  echo
  echo "Examples:"
  echo "  ./app.sh up"
  echo "  ./app.sh down"
}

if [[ "${COMMAND}" != "up" && "${COMMAND}" != "down" ]]; then
  printHelp
  exit 1
fi

COMPOSE_CMD=$(detectComposeCmd)
if [[ -z "${COMPOSE_CMD}" ]]; then
  echo "Error: neither 'docker compose' nor 'docker-compose' is available." >&2
  exit 1
fi

function compose() {
  ${COMPOSE_CMD} -f "${APP_FILE}" "$@"
}

if [[ "${COMMAND}" == "up" ]]; then
  echo "## Starting app..."
  compose up -d
elif [[ "${COMMAND}" == "down" ]]; then
  echo "## Stopping app..."
  compose down
fi

echo "## Done."

if command -v docker >/dev/null 2>&1; then
  docker ps --filter "name=pypepper"
fi
