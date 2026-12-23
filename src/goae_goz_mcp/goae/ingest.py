"""Download official GOÄ XML and BÄK Analogbewertungen/Abrechnungsempfehlungen and build SQLite DB."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .constants import BAEK_AKTUELL_URL, BAEK_ANALOG_PDF_URL, GOAE_XML_ZIP_URL
from .db import build_database, get_default_db_path
from .parser_analog import (
    Abrechnungsempfehlung,
    extract_aktuell_pdf_links,
    parse_baek_analog_pdf,
    parse_empfehlung_pdf,
)
from .parser_goae import parse_goae_xml_zip

HEADERS = {"User-Agent": "goae-mcp/0.1 (+https://github.com/local/goae-mcp)"}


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
    skip_aktuell: bool = False,
    offline: bool = False,
) -> dict[str, int]:
    """Download/load official sources, parse them, and build the GOÄ SQLite + FTS5 database."""
    target_db = db_path or get_default_db_path()
    cache_dir = raw_dir or (target_db.parent / "raw" / "goae")
    cache_dir.mkdir(parents=True, exist_ok=True)

    goae_zip = cache_dir / "goae_xml.zip"
    analog_pdf = cache_dir / "Verzeichnis_der_Analogen_Bewertungen_2020.pdf"
    aktuell_html_path = cache_dir / "baek_aktuell.html"
    empf_dir = cache_dir / "empfehlungen"

    with httpx.Client() as client:
        if not offline:
            print(f"[1/4] Downloading GOÄ XML -> {goae_zip}", file=sys.stderr)
            _download_if_needed(client, GOAE_XML_ZIP_URL, goae_zip, force=force_download)

            print(f"[2/4] Downloading BÄK Analogbewertungen PDF -> {analog_pdf}", file=sys.stderr)
            _download_if_needed(client, BAEK_ANALOG_PDF_URL, analog_pdf, force=force_download)

        if not goae_zip.exists():
            raise FileNotFoundError(f"Missing GOÄ XML archive at {goae_zip}")
        if not analog_pdf.exists():
            raise FileNotFoundError(f"Missing BÄK Analogbewertungen PDF at {analog_pdf}")

        empfehlungen: list[Abrechnungsempfehlung] = []
        if not skip_aktuell:
            if not offline:
                print(
                    f"[3/4] Downloading BÄK Aktuelle Abrechnungsempfehlungen index -> {aktuell_html_path}",
                    file=sys.stderr,
                )
                _download_if_needed(client, BAEK_AKTUELL_URL, aktuell_html_path, force=force_download)

            if aktuell_html_path.exists():
                links = extract_aktuell_pdf_links(aktuell_html_path.read_text(encoding="utf-8", errors="ignore"))
                print(f"      Found {len(links)} BÄK Abrechnungsempfehlung PDFs", file=sys.stderr)
                for link in links:
                    pdf_file = empf_dir / f"{link['slug']}.pdf"
                    if not offline:
                        try:
                            _download_if_needed(client, link["source_url"], pdf_file, force=force_download)
                        except Exception as exc:
                            print(f"      WARN: failed to download {link['source_url']}: {exc}", file=sys.stderr)
                            continue
                    if pdf_file.exists():
                        try:
                            emp = parse_empfehlung_pdf(
                                pdf_file,
                                slug=link["slug"],
                                title=link["title"],
                                published_date=link["published_date"],
                                source_url=link["source_url"],
                            )
                            empfehlungen.append(emp)
                        except Exception as exc:
                            print(f"      WARN: failed to parse {pdf_file.name}: {exc}", file=sys.stderr)

    print("[4/4] Parsing sources and building SQLite + FTS5 database...", file=sys.stderr)
    parsed_goae = parse_goae_xml_zip(goae_zip)
    if parsed_goae.warnings:
        print(f"      GOÄ XML parser warnings: {len(parsed_goae.warnings)}", file=sys.stderr)
        for w in parsed_goae.warnings[:10]:
            print(f"        - {w}", file=sys.stderr)

    analog_items = parse_baek_analog_pdf(analog_pdf, source_url=BAEK_ANALOG_PDF_URL)

    stats = build_database(
        db_path=target_db,
        parsed_goae=parsed_goae,
        analog_items=analog_items,
        empfehlungen=empfehlungen,
        extra_metadata={
            "ingested_at_utc": datetime.now(timezone.utc).isoformat(),
            "goae_source_url": GOAE_XML_ZIP_URL,
            "analog_source_url": BAEK_ANALOG_PDF_URL,
            "aktuell_source_url": BAEK_AKTUELL_URL,
        },
    )
    print(f"Done! Built {target_db}: {stats}", file=sys.stderr)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download official GOÄ XML & BÄK Analogbewertungen and build SQLite DB."
    )
    parser.add_argument("--db", type=Path, default=None, help="Output SQLite DB path (default: data/goae.db)")
    parser.add_argument("--raw-dir", type=Path, default=None, help="Cache directory for raw downloads")
    parser.add_argument("--force", action="store_true", help="Re-download all files even if cached")
    parser.add_argument("--offline", action="store_true", help="Rebuild DB from already-cached raw files")
    parser.add_argument(
        "--skip-aktuell",
        action="store_true",
        help="Skip downloading the 2020–2026 BÄK Aktuelle Abrechnungsempfehlungen PDFs",
    )
    args = parser.parse_args()
    run_ingest(
        db_path=args.db,
        raw_dir=args.raw_dir,
        force_download=args.force,
        skip_aktuell=args.skip_aktuell,
        offline=args.offline,
    )


if __name__ == "__main__":
    main()
