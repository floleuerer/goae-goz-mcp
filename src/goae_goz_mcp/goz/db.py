"""SQLite + FTS5 storage and query layer for GOZ, BZÄK Analogliste, and Beratungsforum."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .parser_bzaek import BeratungsforumBeschluss, BzaekAnalogItem
from .parser_goz import ParsedGoz, normalize_goz_code
from .pricing import compute_fee_schedule

DEFAULT_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "goz.db"


def get_default_db_path() -> Path:
    env_path = os.environ.get("GOZ_DB_PATH")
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
    section_code TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS section_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_code TEXT NOT NULL,
    heading TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_section_rules_sec ON section_rules(section_code);

CREATE TABLE IF NOT EXISTS ziffern (
    number TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    points INTEGER,
    section_code TEXT NOT NULL,
    section_title TEXT NOT NULL,
    rate_frame TEXT NOT NULL,
    notes_json TEXT NOT NULL,
    referenced_codes_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ziffern_section ON ziffern(section_code);

CREATE VIRTUAL TABLE IF NOT EXISTS ziffern_fts USING fts5(
    number,
    description,
    section_title,
    notes,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS analog_items (
    item_id TEXT PRIMARY KEY,
    section_code TEXT NOT NULL,
    section_title TEXT NOT NULL,
    description TEXT NOT NULL,
    referenced_codes_json TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analog_section ON analog_items(section_code);

CREATE VIRTUAL TABLE IF NOT EXISTS analog_fts USING fts5(
    item_id,
    section_code,
    section_title,
    description,
    referenced_codes,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS beschluesse (
    slug TEXT PRIMARY KEY,
    beschluss_nr TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    full_text TEXT NOT NULL,
    source_url TEXT NOT NULL,
    referenced_codes_json TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS beschluesse_fts USING fts5(
    slug,
    beschluss_nr,
    category,
    title,
    summary,
    full_text,
    referenced_codes,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def _build_fts_query(raw: str) -> str:
    tokens = re.findall(r"[0-9A-Za-zÄÖÜäöüß]+", raw)
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens[:10])


def build_database(
    db_path: Path,
    parsed_goz: ParsedGoz,
    analog_items: list[BzaekAnalogItem],
    beschluesse: list[BeratungsforumBeschluss],
    extra_metadata: dict[str, str] | None = None,
) -> dict[str, int]:
    """Create (or atomically replace) the GOZ SQLite + FTS5 database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(".db.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    try:
        conn.executescript(SCHEMA_SQL)

        meta_rows = {
            "catalog_version": "goz-2012",
            "jurabk": parsed_goz.metadata.jurabk,
            "amtabk": parsed_goz.metadata.amtabk,
            "title": parsed_goz.metadata.title,
            "ausfertigung_datum": parsed_goz.metadata.ausfertigung_datum,
            "fundstelle": parsed_goz.metadata.fundstelle,
            "stand": parsed_goz.metadata.stand,
            "point_value_eur": "0.0562421",
            "ziffern_count": str(len(parsed_goz.ziffern)),
            "analog_count": str(len(analog_items)),
            "beschluesse_count": str(len(beschluesse)),
        }
        if extra_metadata:
            meta_rows.update(extra_metadata)
        conn.executemany("INSERT INTO metadata(key, value) VALUES (?, ?)", list(meta_rows.items()))

        conn.executemany(
            "INSERT INTO paragraphs(number, title, text, sort_order) VALUES (?, ?, ?, ?)",
            [(p.number, p.title, p.text, p.sort_order) for p in parsed_goz.paragraphs],
        )

        conn.executemany(
            "INSERT INTO sections(section_code, title, sort_order) VALUES (?, ?, ?)",
            [(s.section_code, s.title, s.sort_order) for s in parsed_goz.sections],
        )

        conn.executemany(
            "INSERT INTO section_rules(section_code, heading, text) VALUES (?, ?, ?)",
            [(r.section_code, r.heading, r.text) for r in parsed_goz.section_rules],
        )

        for z in parsed_goz.ziffern:
            conn.execute(
                """
                INSERT INTO ziffern(
                    number, description, points, section_code, section_title,
                    rate_frame, notes_json, referenced_codes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    z.number,
                    z.description,
                    z.points,
                    z.section_code,
                    z.section_title,
                    z.rate_frame,
                    json.dumps(z.notes, ensure_ascii=False),
                    json.dumps(z.referenced_codes, ensure_ascii=False),
                ),
            )
            conn.execute(
                "INSERT INTO ziffern_fts(number, description, section_title, notes) VALUES (?, ?, ?, ?)",
                (z.number, z.description, z.section_title, "\n".join(z.notes)),
            )

        for a in analog_items:
            conn.execute(
                """
                INSERT INTO analog_items(
                    item_id, section_code, section_title, description,
                    referenced_codes_json, source, source_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    a.item_id,
                    a.section_code,
                    a.section_title,
                    a.description,
                    json.dumps(a.referenced_codes, ensure_ascii=False),
                    a.source,
                    a.source_url,
                ),
            )
            conn.execute(
                """
                INSERT INTO analog_fts(item_id, section_code, section_title, description, referenced_codes)
                VALUES (?, ?, ?, ?, ?)
                """,
                (a.item_id, a.section_code, a.section_title, a.description, " ".join(a.referenced_codes)),
            )

        for b in beschluesse:
            conn.execute(
                """
                INSERT INTO beschluesse(
                    slug, beschluss_nr, category, title, summary, full_text,
                    source_url, referenced_codes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b.slug,
                    b.beschluss_nr,
                    b.category,
                    b.title,
                    b.summary,
                    b.full_text,
                    b.source_url,
                    json.dumps(b.referenced_codes, ensure_ascii=False),
                ),
            )
            conn.execute(
                """
                INSERT INTO beschluesse_fts(
                    slug, beschluss_nr, category, title, summary, full_text, referenced_codes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b.slug,
                    b.beschluss_nr,
                    b.category,
                    b.title,
                    b.summary,
                    b.full_text,
                    " ".join(b.referenced_codes),
                ),
            )

        conn.commit()
    finally:
        conn.close()

    tmp_path.replace(db_path)
    return {
        "paragraphs": len(parsed_goz.paragraphs),
        "sections": len(parsed_goz.sections),
        "section_rules": len(parsed_goz.section_rules),
        "ziffern": len(parsed_goz.ziffern),
        "analog_items": len(analog_items),
        "beschluesse": len(beschluesse),
    }


class GozDatabase:
    """Read-only query interface over the GOZ SQLite database."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"GOZ database not found at {self.db_path}. "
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
                "SELECT section_code, title FROM sections ORDER BY sort_order"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_section_rules(self, section_code: str) -> dict[str, Any]:
        sec = section_code.strip().upper().rstrip(".")
        with self._connect() as conn:
            sec_row = conn.execute(
                "SELECT section_code, title FROM sections WHERE section_code = ?", (sec,)
            ).fetchone()
            rules = conn.execute(
                "SELECT section_code, heading, text FROM section_rules WHERE section_code = ? ORDER BY id",
                (sec,),
            ).fetchall()
            return {
                "section": dict(sec_row) if sec_row else {"section_code": sec, "title": None},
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
                    "hint": "Pass a paragraph number such as '5', '§ 6', '9', or '10' to read the full text.",
                }
            norm = re.sub(r"^§+\s*", "", paragraph.strip()).strip()
            target = f"§ {norm}"
            row = conn.execute(
                "SELECT number, title, text FROM paragraphs WHERE lower(number) = lower(?)",
                (target,),
            ).fetchone()
            if row is None:
                return {"error": f"Paragraph '{paragraph}' not found. Valid GOZ paragraphs are § 1 through § 12."}
            return dict(row)

    def _format_ziffer(
        self, row: sqlite3.Row, conn: sqlite3.Connection, include_context: bool = True
    ) -> dict[str, Any]:
        notes = json.loads(row["notes_json"])
        referenced = json.loads(row["referenced_codes_json"])
        res: dict[str, Any] = {
            "type": "goz_ziffer",
            "number": row["number"],
            "description": row["description"],
            "section": {
                "code": row["section_code"],
                "title": row["section_title"],
            },
            "billing_notes": notes,
            "referenced_codes": referenced,
        }
        if row["points"] is not None:
            res["pricing"] = compute_fee_schedule(row["points"], row["rate_frame"])
        else:
            res["pricing"] = {
                "points": None,
                "rate_frame": row["rate_frame"],
                "single_factor_only": row["rate_frame"] == "fixed_1_0",
                "note": "Variable / percentage-based Zuschlag or Teilleistung — see description & billing_notes.",
            }

        if include_context:
            rules = conn.execute(
                "SELECT heading, text FROM section_rules WHERE section_code = ? ORDER BY id",
                (row["section_code"],),
            ).fetchall()
            res["section_rules"] = [dict(r) for r in rules]

            # Surface Beratungsforum resolutions mentioning this GOZ code
            bf_rows = conn.execute(
                """
                SELECT b.slug, b.beschluss_nr, b.title, b.summary, b.source_url
                FROM beschluesse_fts f
                JOIN beschluesse b ON b.slug = f.slug
                WHERE beschluesse_fts MATCH ?
                LIMIT 8
                """,
                (f'referenced_codes:"{row["number"]}"',),
            ).fetchall()
            if bf_rows:
                res["beratungsforum_beschluesse"] = [dict(r) for r in bf_rows]

        return res

    @staticmethod
    def _format_analog(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "item_id": row["item_id"],
            "section_code": row["section_code"],
            "section_title": row["section_title"],
            "description": row["description"],
            "referenced_codes": json.loads(row["referenced_codes_json"]),
            "source": row["source"],
            "source_url": row["source_url"],
            "billing_hint": (
                "Analogleistung gemäß § 6 Abs. 1 GOZ: Die BZÄK gibt bewusst keine feste Analogziffer vor; "
                "der Zahnarzt wählt eine nach Art, Kosten- und Zeitaufwand gleichwertige GOZ-Leistung "
                "(oder hilfsweise eine geöffnete GOÄ-Leistung nach § 6 Abs. 2 GOZ) und weist diese auf der "
                "Rechnung gemäß § 10 Abs. 4 GOZ als 'entsprechend' aus."
            ),
        }

    @staticmethod
    def _format_beschluss(row: sqlite3.Row, include_full_text: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slug": row["slug"],
            "beschluss_nr": row["beschluss_nr"],
            "category": row["category"],
            "title": row["title"],
            "summary": row["summary"],
            "source_url": row["source_url"],
            "referenced_codes": json.loads(row["referenced_codes_json"]),
        }
        if include_full_text:
            out["full_text"] = row["full_text"]
        return out

    def lookup_ziffer(self, number: str, include_context: bool = True) -> dict[str, Any] | None:
        norm = normalize_goz_code(number)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM ziffern WHERE number = ?", (norm,)).fetchone()
            if row is None:
                return None
            return self._format_ziffer(row, conn, include_context=include_context)

    def search_goz(
        self,
        query: str,
        section: str | None = None,
        include_analog: bool = True,
        limit: int = 15,
    ) -> dict[str, Any]:
        q = query.strip()
        sec = section.strip().upper().rstrip(".") if section else None
        limit = max(1, min(limit, 50))

        with self._connect() as conn:
            hits: list[dict[str, Any]] = []
            seen: set[str] = set()

            exact = self.lookup_ziffer(q, include_context=False)
            if exact and (not sec or exact["section"]["code"] == sec):
                hits.append(exact)
                seen.add(exact["number"])

            fts_q = _build_fts_query(q)
            if fts_q and len(hits) < limit:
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
                    if row["number"] not in seen:
                        hits.append(self._format_ziffer(row, conn, include_context=False))
                        seen.add(row["number"])

            if len(hits) < limit:
                like_pat = f"%{q}%"
                sql = "SELECT * FROM ziffern WHERE (description LIKE ? OR notes_json LIKE ?)"
                params = [like_pat, like_pat]
                if sec:
                    sql += " AND section_code = ?"
                    params.append(sec)
                sql += " LIMIT ?"
                params.append(limit - len(hits))
                for row in conn.execute(sql, params).fetchall():
                    if row["number"] not in seen:
                        hits.append(self._format_ziffer(row, conn, include_context=False))
                        seen.add(row["number"])

            res: dict[str, Any] = {
                "query": q,
                "section_filter": sec,
                "ziffern_count": len(hits),
                "ziffern": hits[:limit],
            }
            if include_analog:
                analog_res = self.search_analog(q, section=sec, limit=min(limit, 8))
                res["bzaek_analogliste"] = analog_res["analog_items"]
                res["beratungsforum_beschluesse"] = analog_res["beschluesse"]
            return res

    def search_analog(
        self,
        query: str = "",
        section: str | None = None,
        include_beschluesse: bool = True,
        limit: int = 15,
    ) -> dict[str, Any]:
        q = query.strip()
        sec = section.strip().upper().rstrip(".") if section else None
        limit = max(1, min(limit, 50))

        with self._connect() as conn:
            analog_hits: list[dict[str, Any]] = []
            seen_ids: set[str] = set()

            if not q:
                sql = "SELECT * FROM analog_items"
                params: list[Any] = []
                if sec:
                    sql += " WHERE section_code = ?"
                    params.append(sec)
                sql += " ORDER BY item_id LIMIT ?"
                params.append(limit)
                for row in conn.execute(sql, params).fetchall():
                    analog_hits.append(self._format_analog(row))
            else:
                fts_q = _build_fts_query(q)
                if fts_q:
                    sql = """
                        SELECT a.*, bm25(analog_fts) AS rank
                        FROM analog_fts
                        JOIN analog_items a ON a.item_id = analog_fts.item_id
                        WHERE analog_fts MATCH ?
                    """
                    params = [fts_q]
                    if sec:
                        sql += " AND a.section_code = ?"
                        params.append(sec)
                    sql += " ORDER BY rank LIMIT ?"
                    params.append(limit)
                    for row in conn.execute(sql, params).fetchall():
                        if row["item_id"] not in seen_ids:
                            analog_hits.append(self._format_analog(row))
                            seen_ids.add(row["item_id"])

                if len(analog_hits) < limit:
                    like_pat = f"%{q}%"
                    sql = "SELECT * FROM analog_items WHERE (description LIKE ? OR referenced_codes_json LIKE ?)"
                    params = [like_pat, like_pat]
                    if sec:
                        sql += " AND section_code = ?"
                        params.append(sec)
                    sql += " LIMIT ?"
                    params.append(limit - len(analog_hits))
                    for row in conn.execute(sql, params).fetchall():
                        if row["item_id"] not in seen_ids:
                            analog_hits.append(self._format_analog(row))
                            seen_ids.add(row["item_id"])

            bf_hits: list[dict[str, Any]] = []
            if include_beschluesse:
                seen_slugs: set[str] = set()
                if not q:
                    for row in conn.execute(
                        "SELECT * FROM beschluesse ORDER BY beschluss_nr LIMIT ?", (limit,)
                    ).fetchall():
                        bf_hits.append(self._format_beschluss(row, include_full_text=False))
                else:
                    fts_q = _build_fts_query(q)
                    if fts_q:
                        for row in conn.execute(
                            """
                            SELECT b.*, bm25(beschluesse_fts) AS rank
                            FROM beschluesse_fts
                            JOIN beschluesse b ON b.slug = beschluesse_fts.slug
                            WHERE beschluesse_fts MATCH ?
                            ORDER BY rank LIMIT ?
                            """,
                            (fts_q, limit),
                        ).fetchall():
                            if row["slug"] not in seen_slugs:
                                bf_hits.append(self._format_beschluss(row, include_full_text=False))
                                seen_slugs.add(row["slug"])
                    if len(bf_hits) < limit:
                        like_pat = f"%{q}%"
                        for row in conn.execute(
                            "SELECT * FROM beschluesse WHERE (title LIKE ? OR full_text LIKE ? OR referenced_codes_json LIKE ?) LIMIT ?",
                            (like_pat, like_pat, like_pat, limit - len(bf_hits)),
                        ).fetchall():
                            if row["slug"] not in seen_slugs:
                                bf_hits.append(self._format_beschluss(row, include_full_text=False))
                                seen_slugs.add(row["slug"])

            return {
                "query": q,
                "section_filter": sec,
                "analog_items_count": len(analog_hits),
                "analog_items": analog_hits,
                "beschluesse_count": len(bf_hits),
                "beschluesse": bf_hits,
            }

    def get_beschluss(self, slug_or_nr: str) -> dict[str, Any] | None:
        key = slug_or_nr.strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM beschluesse WHERE slug = ? OR beschluss_nr = ? OR beschluss_nr = ?",
                (key, key, key.zfill(2) if key.isdigit() else key),
            ).fetchone()
            if row is None:
                return None
            return self._format_beschluss(row, include_full_text=True)

    def check_combinations(self, codes: list[str]) -> dict[str, Any]:
        normalized = [normalize_goz_code(c) for c in codes if c.strip()]
        resolved: list[dict[str, Any]] = []
        not_found: list[str] = []
        code_set: set[str] = set()

        for c in normalized:
            item = self.lookup_ziffer(c, include_context=False)
            if item is None:
                not_found.append(c)
                continue
            resolved.append(item)
            code_set.add(item["number"])

        conflicts: list[dict[str, Any]] = []
        general_restrictions: list[dict[str, Any]] = []

        for item in resolved:
            num = item["number"]
            others = code_set - {num}
            notes = item.get("billing_notes", [])
            refs = set(item.get("referenced_codes", []))
            overlap = sorted(refs & others)
            if overlap:
                conflicts.append(
                    {
                        "source_code": num,
                        "affected_codes": overlap,
                        "severity": "warning",
                        "rules": notes,
                    }
                )
            elif notes:
                for n in notes:
                    if any(
                        kw in n.lower()
                        for kw in ("nicht neben", "nur einmal", "nicht berechnungsfähig", "je sitzung", "je behandlungstag")
                    ):
                        general_restrictions.append({"code": num, "rule": n})

        # Also check Beratungsforum resolutions mentioning >= 2 of the submitted codes!
        bf_hits: list[dict[str, Any]] = []
        with self._connect() as conn:
            for row in conn.execute("SELECT * FROM beschluesse").fetchall():
                refs = set(json.loads(row["referenced_codes_json"]))
                matched = sorted(refs & code_set)
                if len(matched) >= 2:
                    bf_hits.append(
                        {
                            "beschluss_nr": row["beschluss_nr"],
                            "slug": row["slug"],
                            "title": row["title"],
                            "matched_codes": matched,
                            "summary": row["summary"],
                        }
                    )

            section_rule_hits: list[dict[str, Any]] = []
            for sec in sorted({i["section"]["code"] for i in resolved}):
                for r in conn.execute(
                    "SELECT section_code, heading, text FROM section_rules WHERE section_code = ?", (sec,)
                ).fetchall():
                    mentioned = sorted(c for c in code_set if re.search(rf"\b{re.escape(c)}\b", r["text"]))
                    if mentioned:
                        section_rule_hits.append(
                            {"section": r["section_code"], "matched_codes": mentioned, "rule": r["text"]}
                        )

        return {
            "checked_codes": normalized,
            "not_found": not_found,
            "potential_conflicts": conflicts,
            "general_restrictions": general_restrictions,
            "relevant_section_rules": section_rule_hits,
            "relevant_beratungsforum_beschluesse": bf_hits,
            "note": (
                "Surfaces verbatim GOZ billing rules and Beratungsforum resolutions (BZÄK/PKV/Beihilfe). "
                "Always verify tooth-specific (Zahnbezug) and session context."
            ),
        }
