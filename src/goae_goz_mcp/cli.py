"""CLI entrypoint for serving the unified GOÄ + GOZ MCP server."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import Settings


def serve_main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="goae-goz-mcp",
        description="Run the unified German GOÄ + GOZ MCP server (Streamable HTTP by default).",
    )
    parser.add_argument(
        "--goae-db",
        type=Path,
        default=None,
        help="Path to SQLite GOÄ database (default: data/goae.db or GOAE_DB_PATH).",
    )
    parser.add_argument(
        "--goz-db",
        type=Path,
        default=None,
        help="Path to SQLite GOZ database (default: data/goz.db or GOZ_DB_PATH).",
    )
    parser.add_argument(
        "--transport",
        choices=["streamable-http", "http", "stdio"],
        default=None,
        help="MCP transport mode (default: streamable-http; 'http' is accepted as an alias).",
    )
    parser.add_argument("--host", default=None, help="Bind host for HTTP transport (default: 0.0.0.0).")
    parser.add_argument("--port", type=int, default=None, help="Bind port for HTTP transport (default: 8000).")
    parser.add_argument("--path", default=None, help="HTTP endpoint path (default: /mcp).")
    parser.add_argument(
        "--stateless",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run Streamable HTTP in stateless mode (default: True; pass --no-stateless or --stateful for sessions).",
    )
    parser.add_argument(
        "--stateful",
        action="store_true",
        help="Alias for --no-stateless (enable in-memory MCP session tracking).",
    )

    args = parser.parse_args(argv)
    overrides: dict[str, object] = {}
    if args.goae_db is not None:
        overrides["goae_db_path"] = args.goae_db
    if args.goz_db is not None:
        overrides["goz_db_path"] = args.goz_db
    if args.transport is not None:
        overrides["transport"] = "streamable-http" if args.transport == "http" else args.transport
    if args.host is not None:
        overrides["host"] = args.host
    if args.port is not None:
        overrides["port"] = args.port
    if args.path is not None:
        overrides["mcp_path"] = args.path
    if args.stateful:
        overrides["mcp_stateless"] = False
    elif args.stateless is not None:
        overrides["mcp_stateless"] = args.stateless

    cfg = Settings(**overrides)

    # For stdio transport, never log to stdout (MCP protocol uses stdout)
    logging.basicConfig(
        level=logging.DEBUG if cfg.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    from .server import run_server

    run_server(cfg)
