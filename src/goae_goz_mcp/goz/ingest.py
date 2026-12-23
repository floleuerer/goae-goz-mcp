"""Download official GOZ XML, BZÄK Analogliste, and Beratungsforum resolutions and build SQLite DB."""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .constants import BZAEK_ANALOG_URL, BZAEK_BASE_URL, BZAEK_BERATUNGSFORUM_URL, GOZ_XML_ZIP_URL
from .db import build_database, get_default_db_path
from .parser_bzaek import (
    BeratungsforumBeschluss,
    parse_beratungsforum_detail_page,
    parse_beratungsforum_list_page,
    parse_bzaek_analog_html,
)
from .parser_goz import parse_goz_xml_zip

HEADERS = {"User-Agent": "goz-mcp/0.1 (+https://github.com/local/goae-mcp)"}


def _download_if_needed(
    client: httpx.Client,
    url: str,
    dest: Path,
    force: bool = False,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force and dest.stat().st_size > 0:
        return dest
    resp = client.get(url, headers=HEADERS, follow_redirects=True, timeout=60.0)
    resp.raise_for_status()
    dest.write_bytes(resp.content)
    return dest


def run_ingest(
    db_path: Path | None = None,
    raw_dir: Path | None = None,
    force_download: bool = False,
    skip_beratungsforum: bool = False,
    offline: bool = False,
) -> dict[str, int]:
    """Download/load official GOZ & BZÄK sources, parse them, and build data/goz.db."""
    target_db = db_path or get_default_db_path()
    cache_dir = raw_dir or (target_db.parent / "raw" / "goz")
    cache_dir.mkdir(parents=True, exist_ok=True)

    goz_zip = cache_dir / "goz_xml.zip"
    analog_html_path = cache_dir / "bzaek_analog.html"
    bf_dir = cache_dir / "beratungsforum"
    bf_page1_path = bf_dir / "list_page_1.html"

    with httpx.Client() as client:
        if not offline:
            print(f"[1/4] Downloading GOZ XML -> {goz_zip}", file=sys.stderr)
            _download_if_needed(client, GOZ_XML_ZIP_URL, goz_zip, force=force_download)

            print(f"[2/4] Downloading BZÄK Analogliste -> {analog_html_path}", file=sys.stderr)
            _download_if_needed(client, BZAEK_ANALOG_URL, analog_html_path, force=force_download)

        if not goz_zip.exists():
            raise FileNotFoundError(f"Missing GOZ XML archive at {goz_zip}")
        if not analog_html_path.exists():
            raise FileNotFoundError(f"Missing BZÄK Analogliste HTML at {analog_html_path}")

        beschluesse: list[BeratungsforumBeschluss] = []
        if not skip_beratungsforum:
            if not offline:
                print(
                    f"[3/4] Downloading BZÄK Beratungsforum resolutions -> {bf_dir}",
                    file=sys.stderr,
                )
                _download_if_needed(client, BZAEK_BERATUNGSFORUM_URL, bf_page1_path, force=force_download)

            if bf_page1_path.exists():
                stubs_by_slug: dict[str, dict[str, str]] = {}
                p1_stubs, p1_pages = parse_beratungsforum_list_page(
                    bf_page1_path.read_text(encoding="utf-8", errors="ignore")
                )
                for s in p1_stubs:
                    stubs_by_slug[s["slug"]] = s

                # Determine max pagination page number (e.g., 8)
                max_page = 1
                for pu in p1_pages:
                    m = re.search(r"/seite/(\d+)\.html", pu)
                    if m:
                        max_page = max(max_page, int(m.group(1)))

                for page_num in range(2, max_page + 1):
                    page_url = f"{BZAEK_BASE_URL}/goz/beratungsforum-fuer-gebuehrenordnungsfragen/seite/{page_num}.html"
                    page_file = bf_dir / f"list_page_{page_num}.html"
                    if not offline:
                        try:
                            _download_if_needed(client, page_url, page_file, force=force_download)
                        except Exception as exc:
                            print(f"      WARN: failed to fetch page {page_num}: {exc}", file=sys.stderr)
                            continue
                    if page_file.exists():
                        p_stubs, _ = parse_beratungsforum_list_page(
                            page_file.read_text(encoding="utf-8", errors="ignore")
                        )
                        for s in p_stubs:
                            stubs_by_slug[s["slug"]] = s

                print(f"      Found {len(stubs_by_slug)} Beratungsforum Beschlüsse across {max_page} pages", file=sys.stderr)
                for slug, stub in stubs_by_slug.items():
                    detail_file = bf_dir / f"beschluss_{slug}.html"
                    if not offline:
                        try:
                            _download_if_needed(client, stub["source_url"], detail_file, force=force_download)
                        except Exception as exc:
                            print(f"      WARN: failed to fetch {stub['source_url']}: {exc}", file=sys.stderr)
                            continue
                    if detail_file.exists():
                        beschluesse.append(
                            parse_beratungsforum_detail_page(
                                detail_file.read_text(encoding="utf-8", errors="ignore"),
                                stub,
                            )
                        )

    print("[4/4] Parsing sources and building SQLite + FTS5 database...", file=sys.stderr)
    parsed_goz = parse_goz_xml_zip(goz_zip)
    if parsed_goz.warnings:
        print(f"      GOZ XML parser warnings: {len(parsed_goz.warnings)}", file=sys.stderr)
        for w in parsed_goz.warnings[:10]:
            print(f"        - {w}", file=sys.stderr)

    analog_items = parse_bzaek_analog_html(
        analog_html_path.read_text(encoding="utf-8", errors="ignore"),
        source_url=BZAEK_ANALOG_URL,
    )

    stats = build_database(
        db_path=target_db,
        parsed_goz=parsed_goz,
        analog_items=analog_items,
        beschluesse=beschluesse,
        extra_metadata={
            "ingested_at_utc": datetime.now(timezone.utc).isoformat(),
            "goz_source_url": GOZ_XML_ZIP_URL,
            "analog_source_url": BZAEK_ANALOG_URL,
            "beratungsforum_source_url": BZAEK_BERATUNGSFORUM_URL,
        },
    )
    print(f"Done! Built {target_db}: {stats}", file=sys.stderr)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download official GOZ XML, BZÄK Analogliste & Beratungsforum and build SQLite DB."
    )
    parser.add_argument("--db", type=Path, default=None, help="Output SQLite DB path (default: data/goz.db)")
    parser.add_argument("--raw-dir", type=Path, default=None, help="Cache directory for raw downloads")
    parser.add_argument("--force", action="store_true", help="Re-download all files even if cached")
    parser.add_argument("--offline", action="store_true", help="Rebuild DB from already-cached raw files")
    parser.add_argument(
        "--skip-beratungsforum",
        action="store_true",
        help="Skip downloading BZÄK Beratungsforum resolutions",
    )
    args = parser.parse_args()
    run_ingest(
        db_path=args.db,
        raw_dir=args.raw_dir,
        force_download=args.force,
        skip_beratungsforum=args.skip_beratungsforum,
        offline=args.offline,
    )


if __name__ == "__main__":
    main()
