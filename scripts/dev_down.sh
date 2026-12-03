#!/usr/bin/env bash
# Stop the database started by scripts/dev_up.sh.
# Local PostgreSQL instances managed by Postgres.app/Homebrew are left running.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

MODE_FILE=".harness/rd_gate/dev_mode"
mode=""
if [[ -f "${MODE_FILE}" ]]; then
    mode="$(cat "${MODE_FILE}")"
fi

case "${mode}" in
    docker)
        if docker info >/dev/null 2>&1; then
            docker compose stop db
            echo "Stopped the Docker Compose db service (data volume kept)."
        else
            echo "Docker daemon is not running; nothing to stop."
        fi
        ;;
    local | external)
        echo "dev_up used a PostgreSQL instance managed outside this script; leaving it running."
        ;;
    *)
        echo "No dev_up marker found. If Docker Compose started the db, run: docker compose stop db"
        ;;
esac

rm -f "${MODE_FILE}"
