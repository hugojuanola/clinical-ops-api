#!/usr/bin/env bash
# Source this file to keep the URLs available for pytest and uvicorn.
clinical_test_db() {
    local runtime="${CONTAINER_RUNTIME:-podman}" port="${PG_TEST_PORT:-55432}"
    command -v "$runtime" >/dev/null || runtime=docker
    if [[ "${1:-}" == down ]]; then
        "$runtime" rm -fv clinical-ops-test-db
        return
    fi
    local admin_password
    admin_password=$(openssl rand -hex 24) || return 1
    APP_PASSWORD=$(openssl rand -hex 24) || return 1
    export APP_PASSWORD
    export ADMIN_DATABASE_URL="postgresql://postgres:$admin_password@127.0.0.1:$port/postgres"
    export DATABASE_URL="postgresql://clinical_app:$APP_PASSWORD@127.0.0.1:$port/postgres"
    JWT_SECRET=$(openssl rand -hex 32) || return 1
    export JWT_SECRET
    POSTGRES_PASSWORD="$admin_password" "$runtime" run -d --name clinical-ops-test-db \
        -e POSTGRES_PASSWORD -p "127.0.0.1:$port:5432" docker.io/library/postgres:17-alpine || return 1
    for _ in {1..60}; do
        if "$runtime" exec clinical-ops-test-db pg_isready -h 127.0.0.1 -U postgres >/dev/null; then
            uv run python -m scripts.migrate
            return
        fi
        sleep 1
    done
    return 1
}
clinical_test_db "$@"
