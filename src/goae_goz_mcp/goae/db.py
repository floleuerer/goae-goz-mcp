"""SQLite + FTS5 storage and query layer for GOÄ and BÄK Analogbewertungen."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

from .constants import RATE_FRAMES, SINGLE_FACTOR_SECTION_CODES
from .parser_analog import Abrechnungsempfehlung, AnalogItem
from .parser_goae import ParsedGoae, normalize_ziffer
from .pricing import compute_fee_eur, compute_fee_schedule, round_eur

DEFAULT_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "goae.db"


def get_default_db_path() -> Path:
    env_path = os.environ.get("GOAE_DB_PATH")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return DEFAULT_DB_PATH


SCHEMA_SQL = """
PRAGMA journal_mode = DELETE;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paragraphs (
    number TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sections (
    section_code TEXT NOT NULL,
    subsection_code TEXT NOT NULL,
    title TEXT NOT NULL,
    code_range TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    PRIMARY KEY (section_code, subsection_code)
);

CREATE TABLE IF NOT EXISTS section_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_code TEXT NOT NULL,
    subsection_code TEXT NOT NULL,
    heading TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_section_rules_sec ON section_rules(section_code, subsection_code);

CREATE TABLE IF NOT EXISTS ziffern (
    number TEXT PRIMARY KEY,
    base_number TEXT NOT NULL,
    h_marker TEXT NOT NULL,
    description TEXT NOT NULL,
    points INTEGER,
    section_code TEXT NOT NULL,
    section_title TEXT NOT NULL,
    subsection_code TEXT NOT NULL,
    subsection_title TEXT NOT NULL,
    katalog_header TEXT NOT NULL,
    rate_frame TEXT NOT NULL,
    notes_json TEXT NOT NULL,
    referenced_codes_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ziffern_base ON ziffern(base_number);
CREATE INDEX IF NOT EXISTS idx_ziffern_section ON ziffern(section_code, subsection_code);

CREATE VIRTUAL TABLE IF NOT EXISTS ziffern_fts USING fts5(
    number,
    base_number,
    description,
    katalog_header,
    section_title,
    subsection_title,
    notes,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS analog_items (
    code TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    analog_refs_json TEXT NOT NULL,
    total_points INTEGER,
    rate_frame TEXT NOT NULL,
    notes TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS analog_fts USING fts5(
    code,
    description,
    notes,
    analog_ziffern,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS empfehlungen (
    slug TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    published_date TEXT NOT NULL,
    category TEXT NOT NULL,
    source_url TEXT NOT NULL,
    summary TEXT NOT NULL,
    full_text TEXT NOT NULL,
    referenced_codes_json TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS empfehlungen_fts USING fts5(
    slug,
    title,
    category,
    summary,
    full_text,
    referenced_codes,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def _build_fts_query(raw: str) -> str:
    """Turn a user search query into a safe FTS5 prefix query."""
    tokens = re.findall(r"[0-9A-Za-zÄÖÜäöüß]+", raw)
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens[:10])


def build_database(
    db_path: Path,
    parsed_goae: ParsedGoae,
    analog_items: list[AnalogItem],
    empfehlungen: list[Abrechnungsempfehlung],
    extra_metadata: dict[str, str] | None = None,
) -> dict[str, int]:
    """Create (or replace) the GOÄ SQLite database with FTS5 indexes."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(".db.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    try:
        conn.executescript(SCHEMA_SQL)

        # Metadata
        meta_rows = {
            "catalog_version": "goae-1982",
            "jurabk": parsed_goae.metadata.jurabk,
            "amtabk": parsed_goae.metadata.amtabk,
            "title": parsed_goae.metadata.title,
            "ausfertigung_datum": parsed_goae.metadata.ausfertigung_datum,
            "fundstelle": parsed_goae.metadata.fundstelle,
            "stand": parsed_goae.metadata.stand,
            "point_value_eur": "0.0582873",
            "ziffern_count": str(len(parsed_goae.ziffern)),
            "analog_count": str(len(analog_items)),
            "empfehlungen_count": str(len(empfehlungen)),
        }
        if extra_metadata:
            meta_rows.update(extra_metadata)
        conn.executemany(
            "INSERT INTO metadata(key, value) VALUES (?, ?)",
            list(meta_rows.items()),
        )

        # Paragraphs
        conn.executemany(
            "INSERT INTO paragraphs(number, title, text, sort_order) VALUES (?, ?, ?, ?)",
            [(p.number, p.title, p.text, p.sort_order) for p in parsed_goae.paragraphs],
        )

        # Sections
        conn.executemany(
            "INSERT INTO sections(section_code, subsection_code, title, code_range, sort_order) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (s.section_code, s.subsection_code, s.title, s.code_range, s.sort_order)
                for s in parsed_goae.sections
            ],
        )

        # Section rules
        conn.executemany(
            "INSERT INTO section_rules(section_code, subsection_code, heading, text) VALUES (?, ?, ?, ?)",
            [(r.section_code, r.subsection_code, r.heading, r.text) for r in parsed_goae.section_rules],
        )

        # Ziffern + FTS
        ziffer_by_base: dict[str, Any] = {}
        for z in parsed_goae.ziffern:
            ziffer_by_base[z.base_number] = z
            ziffer_by_base[z.number] = z
            conn.execute(
                """
                INSERT INTO ziffern(
                    number, base_number, h_marker, description, points,
                    section_code, section_title, subsection_code, subsection_title,
                    katalog_header, rate_frame, notes_json, referenced_codes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    z.number,
                    z.base_number,
                    z.h_marker,
                    z.description,
                    z.points,
                    z.section_code,
                    z.section_title,
                    z.subsection_code,
                    z.subsection_title,
                    z.katalog_header,
                    z.rate_frame,
                    json.dumps(z.notes, ensure_ascii=False),
                    json.dumps(z.referenced_codes, ensure_ascii=False),
                ),
            )
            conn.execute(
                """
                INSERT INTO ziffern_fts(
                    number, base_number, description, katalog_header,
                    section_title, subsection_title, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    z.number,
                    z.base_number,
                    z.description,
                    z.katalog_header,
                    z.section_title,
                    z.subsection_title,
                    "\n".join(z.notes),
                ),
            )

        # Analog items + FTS (enrich component single_factor_only & points from official Ziffern)
        for item in analog_items:
            enriched_refs: list[dict[str, Any]] = []
            ref_ziffern: list[str] = []
            for ref in item.analog_refs:
                ref_ziffern.append(ref.ziffer)
                official = ziffer_by_base.get(ref.ziffer)
                is_single = ref.single_factor_only or (
                    ref.ziffer in SINGLE_FACTOR_SECTION_CODES
                    or (official is not None and official.rate_frame == "fixed_1_0")
                )
                pts = ref.points if ref.points is not None else (official.points if official else None)
                enriched_refs.append(
                    {
                        "ziffer": ref.ziffer,
                        "multiplier": ref.multiplier,
                        "single_factor_only": is_single,
                        "reduced_frame": ref.reduced_frame,
                        "qualifier": ref.qualifier,
                        "points": pts,
                        "official_description": official.description if official else "",
                    }
                )

            conn.execute(
                """
                INSERT INTO analog_items(
                    code, description, analog_refs_json, total_points,
                    rate_frame, notes, source, source_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.code,
                    item.description,
                    json.dumps(enriched_refs, ensure_ascii=False),
                    item.total_points,
                    item.rate_frame,
                    item.notes,
                    item.source,
                    item.source_url,
                ),
            )
            conn.execute(
                """
                INSERT INTO analog_fts(code, description, notes, analog_ziffern)
                VALUES (?, ?, ?, ?)
                """,
                (
                    item.code,
                    item.description,
                    item.notes,
                    " ".join(ref_ziffern),
                ),
            )

        # Aktuelle Abrechnungsempfehlungen + FTS
        for emp in empfehlungen:
            conn.execute(
                """
                INSERT INTO empfehlungen(
                    slug, title, published_date, category, source_url,
                    summary, full_text, referenced_codes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    emp.slug,
                    emp.title,
                    emp.published_date,
                    emp.category,
                    emp.source_url,
                    emp.summary,
                    emp.full_text,
                    json.dumps(emp.referenced_codes, ensure_ascii=False),
                ),
            )
            conn.execute(
                """
                INSERT INTO empfehlungen_fts(
                    slug, title, category, summary, full_text, referenced_codes
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    emp.slug,
                    emp.title,
                    emp.category,
                    emp.summary,
                    emp.full_text,
                    " ".join(emp.referenced_codes),
                ),
            )

        conn.commit()
    finally:
        conn.close()

    tmp_path.replace(db_path)
    return {
        "paragraphs": len(parsed_goae.paragraphs),
        "sections": len(parsed_goae.sections),
        "section_rules": len(parsed_goae.section_rules),
        "ziffern": len(parsed_goae.ziffern),
        "analog_items": len(analog_items),
        "empfehlungen": len(empfehlungen),
    }


def _compute_analog_fee_summary(
    analog_refs: list[dict[str, Any]],
    rate_frame: str,
    code: str,
) -> dict[str, Any]:
    """Compute exact EUR breakdown for a BÄK Analogbewertung, honoring 1.0x-only subcomponents."""
    frame = RATE_FRAMES.get(rate_frame, RATE_FRAMES["standard"])
    # Special case: A 7015 has two alternative/separate eye codes (primary eye + other eye)
    refs_for_sum = analog_refs[:1] if code == "A 7015" else analog_refs

    def sum_at(factor: Decimal) -> float:
        total = Decimal("0.00")
        for r in refs_for_sum:
            pts = r.get("points")
            if pts is None:
                continue
            mult = Decimal(str(r.get("multiplier", 1.0)))
            eff_factor = Decimal("1.0") if r.get("single_factor_only") else factor
            unit_eur = compute_fee_eur(pts, eff_factor)
            total += round_eur(unit_eur * mult)
        return float(round_eur(total))

    return {
        "rate_frame": frame.name,
        "rate_frame_label": frame.label_de,
        "legal_basis": f"§ 6 Abs. 2 GOÄ i.V.m. {frame.legal_basis}",
        "factors": {
            "min": float(frame.min_factor),
            "threshold_regelhoechstsatz": float(frame.threshold_factor),
            "max_hoechstsatz": float(frame.max_factor),
            "basistarif_max": float(frame.basis_max_factor),
            "standardtarif_max": float(frame.standard_max_factor),
        },
        "fees_eur": {
            "1.0x": sum_at(Decimal("1.0")),
            "threshold": sum_at(frame.threshold_factor),
            "max": sum_at(frame.max_factor),
            "basistarif_max": sum_at(frame.basis_max_factor),
            "standardtarif_max": sum_at(frame.standard_max_factor),
        },
    }


class GoaeDatabase:
    """Read-only query interface over the GOÄ SQLite database."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"GOÄ database not found at {self.db_path}. "
                "Run `uv run goae-goz-ingest` to download official sources and build the database."
            )

    def _connect(self) -> closing[sqlite3.Connection]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return closing(conn)

    def get_metadata(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM metadata ORDER BY key").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def list_sections(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT section_code, subsection_code, title, code_range "
                "FROM sections ORDER BY sort_order"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_section_rules(
        self, section_code: str, subsection_code: str | None = None
    ) -> dict[str, Any]:
        sec = section_code.strip().upper().rstrip(".")
        sub = subsection_code.strip().upper().rstrip(".") if subsection_code else None
        with self._connect() as conn:
            sec_rows = conn.execute(
                "SELECT section_code, subsection_code, title, code_range "
                "FROM sections WHERE section_code = ? ORDER BY sort_order",
                (sec,),
            ).fetchall()
            if sub:
                rules = conn.execute(
                    "SELECT section_code, subsection_code, heading, text "
                    "FROM section_rules WHERE section_code = ? AND (subsection_code = ? OR subsection_code = '') "
                    "ORDER BY id",
                    (sec, sub),
                ).fetchall()
            else:
                rules = conn.execute(
                    "SELECT section_code, subsection_code, heading, text "
                    "FROM section_rules WHERE section_code = ? ORDER BY id",
                    (sec,),
                ).fetchall()
            return {
                "section": sec,
                "subsection": sub,
                "structure": [dict(r) for r in sec_rows],
                "rules": [dict(r) for r in rules],
            }

    def get_paragraph(self, paragraph: str | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            if not paragraph:
                rows = conn.execute(
                    "SELECT number, title FROM paragraphs ORDER BY sort_order"
                ).fetchall()
                return {
                    "paragraphs": [dict(r) for r in rows],
                    "hint": "Pass a paragraph number such as '5', '§ 6', '6a', or '12' to read the full text.",
                }

            norm = paragraph.strip()
            norm = re.sub(r"^§+\s*", "", norm).strip()
            target = f"§ {norm}"
            row = conn.execute(
                "SELECT number, title, text FROM paragraphs WHERE lower(number) = lower(?)",
                (target,),
            ).fetchone()
            if row is None:
                return {"error": f"Paragraph '{paragraph}' not found. Valid paragraphs are § 1 through § 14 (including § 5a, § 5b, § 6a)."}
            return dict(row)

    def _format_ziffer_row(
        self, row: sqlite3.Row, conn: sqlite3.Connection, include_context: bool = True
    ) -> dict[str, Any]:
        notes = json.loads(row["notes_json"])
        referenced = json.loads(row["referenced_codes_json"])
        result: dict[str, Any] = {
            "type": "goae_ziffer",
            "number": row["number"],
            "base_number": row["base_number"],
            "h_marker": row["h_marker"] or None,
            "description": row["description"],
            "katalog_header": row["katalog_header"] or None,
            "section": {
                "code": row["section_code"],
                "title": row["section_title"],
                "subsection_code": row["subsection_code"] or None,
                "subsection_title": row["subsection_title"] or None,
            },
            "billing_notes": notes,
            "referenced_codes": referenced,
        }
        if row["points"] is not None:
            result["pricing"] = compute_fee_schedule(row["points"], row["rate_frame"])
        else:
            result["pricing"] = {
                "points": None,
                "rate_frame": row["rate_frame"],
                "single_factor_only": row["rate_frame"] == "fixed_1_0",
                "note": "Variable / percentage-based Zuschlag — see billing_notes for exact formula and cap.",
            }

        if include_context:
            rules = conn.execute(
                "SELECT subsection_code, heading, text FROM section_rules "
                "WHERE section_code = ? AND (subsection_code = '' OR subsection_code = ?) ORDER BY id",
                (row["section_code"], row["subsection_code"]),
            ).fetchall()
            result["section_rules"] = [dict(r) for r in rules]

            # Find BÄK Analogbewertungen referencing this official Ziffer
            related_analog = conn.execute(
                """
                SELECT a.code, a.description, a.total_points, a.rate_frame
                FROM analog_fts f
                JOIN analog_items a ON a.code = f.code
                WHERE analog_fts MATCH ?
                LIMIT 10
                """,
                (f'analog_ziffern:"{row["base_number"]}"',),
            ).fetchall()
            if related_analog:
                result["used_analogously_by"] = [dict(r) for r in related_analog]

        return result

    def _format_analog_row(self, row: sqlite3.Row) -> dict[str, Any]:
        refs = json.loads(row["analog_refs_json"])
        return {
            "type": "analog_bewertung",
            "code": row["code"],
            "description": row["description"],
            "analog_refs": refs,
            "total_points": row["total_points"],
            "pricing": _compute_analog_fee_summary(refs, row["rate_frame"], row["code"]),
            "notes": row["notes"] or None,
            "source": row["source"],
            "source_url": row["source_url"] or None,
            "billing_hint": (
                "Bei der Analogabrechnung nach § 6 Abs. 2 GOÄ sind auf der Rechnung die erbrachte "
                "Leistung verständlich zu beschreiben sowie die entsprechend herangezogene GOÄ-Nummer "
                "mit dem Zusatz 'entsprechend' (oder 'analog') anzugeben (§ 12 Abs. 4 GOÄ)."
            ),
        }

    def lookup_code(self, code: str, include_context: bool = True) -> dict[str, Any] | None:
        """Look up an official GOÄ Ziffer (e.g. '1', 'K1', '3562', '3562.H1') or BÄK A-code ('A 36', 'A707')."""
        norm = normalize_ziffer(code)
        with self._connect() as conn:
            # Check Analogbewertung first if starts with "A " + digit
            if re.match(r"^A\s+\d", norm):
                row = conn.execute(
                    "SELECT * FROM analog_items WHERE lower(code) = lower(?)",
                    (norm,),
                ).fetchone()
                if row is not None:
                    return self._format_analog_row(row)

            # Exact match on official GOÄ number
            row = conn.execute(
                "SELECT * FROM ziffern WHERE lower(number) = lower(?)",
                (norm,),
            ).fetchone()
            if row is not None:
                return self._format_ziffer_row(row, conn, include_context=include_context)

            # Fallback match on base_number (e.g. user enters '3562' -> matches '3562.H1')
            row = conn.execute(
                "SELECT * FROM ziffern WHERE lower(base_number) = lower(?)",
                (norm,),
            ).fetchone()
            if row is not None:
                return self._format_ziffer_row(row, conn, include_context=include_context)

            return None

    def search_goae(
        self,
        query: str,
        section: str | None = None,
        include_analog: bool = True,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Search official GOÄ Ziffern (and optionally BÄK Analogbewertungen + Empfehlungen)."""
        q = query.strip()
        sec = section.strip().upper().rstrip(".") if section else None
        limit = max(1, min(limit, 50))

        with self._connect() as conn:
            ziffer_hits: list[dict[str, Any]] = []
            seen_nums: set[str] = set()

            # 1. Exact code match boost
            exact = self.lookup_code(q, include_context=False)
            if exact and exact["type"] == "goae_ziffer":
                if not sec or exact["section"]["code"] == sec:
                    ziffer_hits.append(exact)
                    seen_nums.add(exact["number"])

            # 2. FTS5 search
            fts_q = _build_fts_query(q)
            if fts_q and len(ziffer_hits) < limit:
                sql = """
                    SELECT z.*, bm25(ziffern_fts) AS rank
                    FROM ziffern_fts
                    JOIN ziffern z ON z.number = ziffern_fts.number
                    WHERE ziffern_fts MATCH ?
                """
                params: list[Any] = [fts_q]
                if sec:
                    sql += " AND z.section_code = ?"
                    params.append(sec)
                sql += " ORDER BY rank LIMIT ?"
                params.append(limit)
                for row in conn.execute(sql, params).fetchall():
                    if row["number"] not in seen_nums:
                        ziffer_hits.append(self._format_ziffer_row(row, conn, include_context=False))
                        seen_nums.add(row["number"])

            # 3. Substring LIKE fallback (handles German compound words like "Duplexsonographie" for "sonographie")
            if len(ziffer_hits) < limit:
                like_pat = f"%{q}%"
                sql = """
                    SELECT * FROM ziffern
                    WHERE (description LIKE ? OR katalog_header LIKE ? OR notes_json LIKE ?)
                """
                params = [like_pat, like_pat, like_pat]
                if sec:
                    sql += " AND section_code = ?"
                    params.append(sec)
                sql += " LIMIT ?"
                params.append(limit - len(ziffer_hits))
                for row in conn.execute(sql, params).fetchall():
                    if row["number"] not in seen_nums:
                        ziffer_hits.append(self._format_ziffer_row(row, conn, include_context=False))
                        seen_nums.add(row["number"])

            response: dict[str, Any] = {
                "query": q,
                "section_filter": sec,
                "ziffern_count": len(ziffer_hits),
                "ziffern": ziffer_hits[:limit],
            }

            if include_analog:
                analog_res = self.search_analog(q, limit=min(limit, 8))
                response["analog_bewertungen"] = analog_res["analog_items"]
                response["aktuelle_abrechnungsempfehlungen"] = analog_res["empfehlungen"]

            return response

    def search_analog(
        self,
        query: str = "",
        category: str | None = None,
        include_empfehlungen: bool = True,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Search BÄK Analogbewertungen (A-Ziffern) and recent Abrechnungsempfehlungen (2020–2026)."""
        q = query.strip()
        limit = max(1, min(limit, 50))

        with self._connect() as conn:
            analog_hits: list[dict[str, Any]] = []
            seen_codes: set[str] = set()

            if not q:
                for row in conn.execute("SELECT * FROM analog_items ORDER BY code LIMIT ?", (limit,)).fetchall():
                    analog_hits.append(self._format_analog_row(row))
            else:
                # Exact A-code match
                norm = normalize_ziffer(q)
                if re.match(r"^A\s+\d", norm):
                    row = conn.execute(
                        "SELECT * FROM analog_items WHERE lower(code) = lower(?)", (norm,)
                    ).fetchone()
                    if row:
                        analog_hits.append(self._format_analog_row(row))
                        seen_codes.add(row["code"])

                fts_q = _build_fts_query(q)
                if fts_q and len(analog_hits) < limit:
                    for row in conn.execute(
                        """
                        SELECT a.*, bm25(analog_fts) AS rank
                        FROM analog_fts
                        JOIN analog_items a ON a.code = analog_fts.code
                        WHERE analog_fts MATCH ?
                        ORDER BY rank LIMIT ?
                        """,
                        (fts_q, limit),
                    ).fetchall():
                        if row["code"] not in seen_codes:
                            analog_hits.append(self._format_analog_row(row))
                            seen_codes.add(row["code"])

                if len(analog_hits) < limit:
                    like_pat = f"%{q}%"
                    for row in conn.execute(
                        "SELECT * FROM analog_items WHERE description LIKE ? OR notes LIKE ? OR analog_refs_json LIKE ? LIMIT ?",
                        (like_pat, like_pat, like_pat, limit - len(analog_hits)),
                    ).fetchall():
                        if row["code"] not in seen_codes:
                            analog_hits.append(self._format_analog_row(row))
                            seen_codes.add(row["code"])

            emp_hits: list[dict[str, Any]] = []
            if include_empfehlungen:
                seen_slugs: set[str] = set()
                if not q:
                    sql = "SELECT * FROM empfehlungen"
                    params: list[Any] = []
                    if category:
                        sql += " WHERE category LIKE ?"
                        params.append(f"%{category}%")
                    sql += " ORDER BY published_date DESC LIMIT ?"
                    params.append(limit)
                    for row in conn.execute(sql, params).fetchall():
                        emp_hits.append(self._format_empfehlung_row(row, include_full_text=False))
                else:
                    fts_q = _build_fts_query(q)
                    if fts_q:
                        sql = """
                            SELECT e.*, bm25(empfehlungen_fts) AS rank
                            FROM empfehlungen_fts
                            JOIN empfehlungen e ON e.slug = empfehlungen_fts.slug
                            WHERE empfehlungen_fts MATCH ?
                        """
                        params = [fts_q]
                        if category:
                            sql += " AND e.category LIKE ?"
                            params.append(f"%{category}%")
                        sql += " ORDER BY rank LIMIT ?"
                        params.append(limit)
                        for row in conn.execute(sql, params).fetchall():
                            if row["slug"] not in seen_slugs:
                                emp_hits.append(self._format_empfehlung_row(row, include_full_text=False))
                                seen_slugs.add(row["slug"])

                    if len(emp_hits) < limit:
                        like_pat = f"%{q}%"
                        sql = "SELECT * FROM empfehlungen WHERE (title LIKE ? OR full_text LIKE ? OR referenced_codes_json LIKE ?)"
                        params = [like_pat, like_pat, like_pat]
                        if category:
                            sql += " AND category LIKE ?"
                            params.append(f"%{category}%")
                        sql += " ORDER BY published_date DESC LIMIT ?"
                        params.append(limit - len(emp_hits))
                        for row in conn.execute(sql, params).fetchall():
                            if row["slug"] not in seen_slugs:
                                emp_hits.append(self._format_empfehlung_row(row, include_full_text=False))
                                seen_slugs.add(row["slug"])

            return {
                "query": q,
                "analog_items_count": len(analog_hits),
                "analog_items": analog_hits,
                "empfehlungen_count": len(emp_hits),
                "empfehlungen": emp_hits,
            }

    def get_empfehlung(self, slug: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM empfehlungen WHERE slug = ?", (slug.strip(),)).fetchone()
            if row is None:
                return None
            return self._format_empfehlung_row(row, include_full_text=True)

    @staticmethod
    def _format_empfehlung_row(row: sqlite3.Row, include_full_text: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slug": row["slug"],
            "title": row["title"],
            "published_date": row["published_date"] or None,
            "category": row["category"],
            "source_url": row["source_url"],
            "referenced_codes": json.loads(row["referenced_codes_json"]),
            "summary": row["summary"],
        }
        if include_full_text:
            out["full_text"] = row["full_text"]
        return out

    def check_combinations(self, codes: list[str]) -> dict[str, Any]:
        """Check explicit GOÄ exclusion/combination rules across a list of codes."""
        normalized: list[str] = [normalize_ziffer(c) for c in codes if c.strip()]
        resolved: list[dict[str, Any]] = []
        not_found: list[str] = []

        # Map each submitted code to all base numbers it represents (for analog items, include underlying Ziffern too)
        submitted_base_set: set[str] = set()
        code_to_bases: dict[str, set[str]] = {}

        for raw_c in normalized:
            item = self.lookup_code(raw_c, include_context=False)
            if item is None:
                not_found.append(raw_c)
                continue
            resolved.append(item)
            if item["type"] == "goae_ziffer":
                bases = {item["number"], item["base_number"]}
                code_to_bases[item["number"]] = bases
                submitted_base_set.update(bases)
            else:
                bases = {item["code"]}
                for ref in item.get("analog_refs", []):
                    bases.add(ref["ziffer"])
                code_to_bases[item["code"]] = bases
                submitted_base_set.update(bases)

        conflicts: list[dict[str, Any]] = []
        general_billing_notes: list[dict[str, Any]] = []

        for item in resolved:
            if item["type"] == "goae_ziffer":
                code_id = item["number"]
                own_bases = code_to_bases[code_id]
                other_bases = submitted_base_set - own_bases
                notes = item.get("billing_notes", [])
                ref_codes = set(item.get("referenced_codes", []))
                overlap = sorted(ref_codes & other_bases)
                if overlap:
                    conflicts.append(
                        {
                            "source_code": code_id,
                            "affected_codes": overlap,
                            "severity": "warning",
                            "rules": notes,
                        }
                    )
                elif notes:
                    # Also flag single-service / exclusive rules (like Nr. 3: "nur als einzige Leistung")
                    for note in notes:
                        if any(
                            kw in note.lower()
                            for kw in (
                                "als einzige leistung",
                                "nicht neben",
                                "nicht zusammen",
                                "nicht nebeneinander",
                                "einmal im behandlungsfall",
                                "einmal je sitzung",
                            )
                        ):
                            general_billing_notes.append({"code": code_id, "rule": note})
            else:
                code_id = item["code"]
                notes_str = item.get("notes") or ""
                if notes_str:
                    general_billing_notes.append({"code": code_id, "rule": notes_str})

        # Also check section-level rules that mention >=2 of the submitted codes
        section_rule_hits: list[dict[str, Any]] = []
        sections_seen = {
            item["section"]["code"] for item in resolved if item["type"] == "goae_ziffer"
        }
        with self._connect() as conn:
            for sec in sorted(sections_seen):
                rows = conn.execute(
                    "SELECT section_code, subsection_code, heading, text FROM section_rules WHERE section_code = ?",
                    (sec,),
                ).fetchall()
                for r in rows:
                    txt = r["text"]
                    mentioned = {c for c in submitted_base_set if re.search(rf"\b{re.escape(c)}\b", txt)}
                    if len(mentioned) >= 2 or (
                        len(mentioned) == 1
                        and any(k in txt.lower() for k in ("nicht nebeneinander", "nicht zusammen", "nur einmal"))
                    ):
                        section_rule_hits.append(
                            {
                                "section": r["section_code"],
                                "subsection": r["subsection_code"] or None,
                                "matched_codes": sorted(mentioned),
                                "rule": txt,
                            }
                        )

        return {
            "checked_codes": normalized,
            "not_found": not_found,
            "potential_conflicts": conflicts,
            "general_restrictions": general_billing_notes,
            "relevant_section_rules": section_rule_hits,
            "note": (
                "This check surfaces verbatim GOÄ exclusion and bundling rules from the official law "
                "and BÄK Analogbewertungen. Always verify clinical context (e.g., same session vs. "
                "separate diagnosis/Behandlungsfall)."
            ),
        }
