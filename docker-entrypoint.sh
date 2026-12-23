#!/usr/bin/env sh
set -eu

# Allow running arbitrary one-off commands (e.g. `docker compose run --rm goae-goz-mcp goae-goz-ingest --force`)
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

GOAE_DB="${GOAE_DB_PATH:-/app/data/goae.db}"
GOZ_DB="${GOZ_DB_PATH:-/app/data/goz.db}"

# Auto-ingest missing databases on first boot
if [ ! -f "$GOAE_DB" ] || [ ! -f "$GOZ_DB" ]; then
    echo "[entrypoint] Database(s) missing — running initial GOÄ/GOZ ingestion..." >&2
    goae-goz-ingest --data-dir /app/data
fi

exec goae-goz-mcp
