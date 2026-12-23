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

STATELESS_FLAG="--stateless"
case "${MCP_STATELESS:-true}" in
    0|false|FALSE|no|NO)
        STATELESS_FLAG="--stateful"
        ;;
esac

exec goae-goz-mcp \
    --transport http \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --path "${MCP_PATH:-/mcp}" \
    --goae-db "$GOAE_DB" \
    --goz-db "$GOZ_DB" \
    $STATELESS_FLAG
