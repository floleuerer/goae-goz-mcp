"""Unified CLI to download and build both GOÄ (data/goae.db) and GOZ (data/goz.db) databases."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .goae.ingest import run_ingest as run_goae_ingest
from .goz.ingest import run_ingest as run_goz_ingest


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download official GOÄ & GOZ sources (incl. BÄK/BZÄK Analogbewertungen) and build SQLite DBs."
    )
    parser.add_argument(
        "--only",
        choices=["goae", "goz"],
        default=None,
        help="Only ingest one catalog (default: both GOÄ and GOZ).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Base data directory for goae.db, goz.db, and raw/ cache (default: ./data).",
    )
    parser.add_argument("--force", action="store_true", help="Re-download all files even if cached.")
    parser.add_argument("--offline", action="store_true", help="Rebuild DBs from already-cached raw files.")
    args = parser.parse_args()

    goae_db = (args.data_dir / "goae.db") if args.data_dir else None
    goae_raw = (args.data_dir / "raw" / "goae") if args.data_dir else None
    goz_db = (args.data_dir / "goz.db") if args.data_dir else None
    goz_raw = (args.data_dir / "raw" / "goz") if args.data_dir else None

    if args.only in (None, "goae"):
        print("=== Ingesting GOÄ + BÄK Analogbewertungen ===", file=sys.stderr)
        run_goae_ingest(
            db_path=goae_db,
            raw_dir=goae_raw,
            force_download=args.force,
            offline=args.offline,
        )

    if args.only in (None, "goz"):
        print("=== Ingesting GOZ + BZÄK Analogliste & Beratungsforum ===", file=sys.stderr)
        run_goz_ingest(
            db_path=goz_db,
            raw_dir=goz_raw,
            force_download=args.force,
            offline=args.offline,
        )


if __name__ == "__main__":
    main()
