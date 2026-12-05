#!/usr/bin/env bash
# Prepare the local RD gate PostgreSQL database:
#   1. create .env from .env.example when missing (never overwrite),
#   2. use RD_GATE_DATABASE_URL when set,
#   3. otherwise probe a running local PostgreSQL (PATH/Postgres.app/Homebrew),
#   4. otherwise start the Compose db service when Docker is available,
#   5. create the database when needed, apply migrations and load seeds.
#
# Credentials and machine-specific paths are never hardcoded here; everything
# comes from .env or the environment.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

MODE_DIR=".harness/rd_gate"
MODE_FILE="${MODE_DIR}/dev_mode"

ensure_env_file() {
    if [[ ! -f .env ]]; then
        cp .env.example .env
        echo "Created .env from .env.example (edit it if you need custom settings)."
    fi
}

load_env() {
    if [[ -f .env ]]; then
        set -a
        # shellcheck disable=SC1091
        source .env
        set +a
    fi
}

sort_versions() {
    sort -V 2>/dev/null || sort
}

find_local_psql() {
    if command -v psql >/dev/null 2>&1; then
        command -v psql
        return 0
    fi

    local candidates=() pattern path
    for pattern in \
        "/Applications/Postgres.app/Contents/Versions/*/bin/psql" \
        "/opt/homebrew/opt/postgresql@*/bin/psql" \
        "/usr/local/opt/postgresql@*/bin/psql"; do
        while IFS= read -r path; do
            [[ -n "${path}" ]] && candidates+=("${path}")
        done < <(compgen -G "${pattern}" 2>/dev/null | sort_versions)
    done

    local index
    for ((index = ${#candidates[@]} - 1; index >= 0; index--)); do
        path="${candidates[index]}"
        if [[ -x "${path}" ]]; then
            printf '%s\n' "${path}"
            return 0
        fi
    done
    return 1
}

local_pg_ready() {
    local psql_bin="$1"
    local port="${PGPORT:-5432}"

    "${psql_bin}" -h 127.0.0.1 -p "${port}" -d postgres -Atc "select 1" >/dev/null 2>&1 || return 1
    local has_vector
    has_vector="$("${psql_bin}" -h 127.0.0.1 -p "${port}" -d postgres -Atc \
        "select 1 from pg_available_extensions where name = 'vector'" 2>/dev/null || true)"
    [[ "${has_vector}" == "1" ]]
}

redact_url() {
    printf '%s\n' "$1" | sed -E 's#(://)[^/@]+@#\1***@#'
}

prepare_database() {
    local database_url="$1"
    # Pass the DSN through the environment (not argv) and install the platform
    # extra implicitly, so a fresh checkout works without a prior uv sync.
    local embedder="${RD_GATE_EMBEDDER:-hash}"
    if ! RD_GATE_DATABASE_URL="${database_url}" RD_GATE_EMBEDDER="${embedder}" \
        uv run --extra platform \
        python -m services.rd_gate.db.migrations --seed --embedder "${embedder}"; then
        cat >&2 <<'EOF'
Database preparation failed.
Ensure PostgreSQL 16+ is reachable and the pgvector extension is available,
or set RD_GATE_DATABASE_URL in .env to a working instance.
EOF
        exit 1
    fi
}

print_next_steps() {
    local mode="$1"
    local database_url="$2"
    local safe_url
    safe_url="$(redact_url "${database_url}")"

    echo
    echo "Database ready (${mode}): ${safe_url}"
    echo
    echo "Start the API service with:"
    case "${mode}" in
        external)
            echo "  # RD_GATE_DATABASE_URL is already set in your environment/.env."
            ;;
        local)
            echo "  set -a; source .env; set +a"
            echo "  export RD_GATE_DATABASE_URL='${safe_url}'"
            ;;
        docker)
            echo "  set -a; source .env; set +a"
            echo '  export RD_GATE_DATABASE_URL="postgresql:///${RD_GATE_POSTGRES_DB:-rd_gate}?host=127.0.0.1&port=${RD_GATE_POSTGRES_PORT:-5432}&user=${RD_GATE_POSTGRES_USER:-rd_gate}"'
            ;;
    esac
    echo "  uv run uvicorn services.rd_gate.api.app:app --host 127.0.0.1 --port 8000"
    echo
    if [[ "${mode}" == "docker" ]]; then
        echo "Stop the database started by this script:"
        echo "  bash scripts/dev_down.sh"
    else
        echo "This PostgreSQL instance is managed outside the script; dev_down will leave it running."
    fi
}

main() {
    ensure_env_file
    load_env

    mkdir -p "${MODE_DIR}"

    if [[ -n "${RD_GATE_DATABASE_URL:-}" ]]; then
        echo "Using RD_GATE_DATABASE_URL from .env/environment."
        prepare_database "${RD_GATE_DATABASE_URL}"
        printf '%s\n' "external" >"${MODE_FILE}"
        print_next_steps "external" "${RD_GATE_DATABASE_URL}"
        return 0
    fi

    local psql_bin
    psql_bin="$(find_local_psql || true)"
    if [[ -n "${psql_bin}" ]] && local_pg_ready "${psql_bin}"; then
        local port="${PGPORT:-5432}"
        local dbname="${RD_GATE_POSTGRES_DB:-rd_gate}"
        local database_url="postgresql://127.0.0.1:${port}/${dbname}"
        echo "Detected a local PostgreSQL instance via ${psql_bin}."
        prepare_database "${database_url}"
        printf '%s\n' "local" >"${MODE_FILE}"
        print_next_steps "local" "${database_url}"
        return 0
    fi

    if docker info >/dev/null 2>&1; then
        echo "Starting PostgreSQL 16 (pgvector) with Docker Compose..."
        docker compose up -d db

        local user="${RD_GATE_POSTGRES_USER:-rd_gate}"
        local dbname="${RD_GATE_POSTGRES_DB:-rd_gate}"
        local port="${RD_GATE_POSTGRES_PORT:-5432}"
        local attempt
        for attempt in {1..60}; do
            if docker compose exec -T db pg_isready -U "${user}" -d "${dbname}" >/dev/null 2>&1; then
                break
            fi
            if [[ "${attempt}" -eq 60 ]]; then
                echo "Docker database did not become ready in 60 seconds. Check 'docker compose logs db'." >&2
                exit 1
            fi
            sleep 1
        done

        local database_url="postgresql:///${dbname}?host=127.0.0.1&port=${port}&user=${user}"
        prepare_database "${database_url}"
        printf '%s\n' "docker" >"${MODE_FILE}"
        print_next_steps "docker" "${database_url}"
        return 0
    fi

    cat >&2 <<'EOF'
No PostgreSQL was found and Docker is not available.

Install one of the following, then rerun bash scripts/dev_up.sh:
  - Docker Desktop: https://www.docker.com/products/docker-desktop/
  - PostgreSQL 16 with pgvector:
      brew install postgresql pgvector
      brew services start postgresql
  - Postgres.app: https://postgresapp.com/
Or set RD_GATE_DATABASE_URL in .env to an existing PostgreSQL 16+ instance
with the pgvector extension.
EOF
    exit 1
}

main "$@"
