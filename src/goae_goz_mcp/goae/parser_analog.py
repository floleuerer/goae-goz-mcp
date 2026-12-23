"""Parsers for official BÄK Analogbewertungen (Verzeichnis PDF) and Aktuelle Abrechnungsempfehlungen."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
import pymupdf

from .constants import BAEK_BASE_URL
from .parser_goae import extract_referenced_codes, normalize_ziffer


@dataclass
class AnalogRef:
    """One GOÄ Ziffer referenced analogously by an Analogbewertung."""

    ziffer: str  # e.g. "33", "684", "5855"
    multiplier: float = 1.0  # e.g. 1.0, 6.0, 3.5, 1.75
    single_factor_only: bool = False  # e.g. "(Einfachsatz)"
    reduced_frame: bool = False  # marked with *
    qualifier: str = ""  # e.g. "je Sitzung", "für das andere Auge"
    points: int | None = None  # points for this analog component


@dataclass
class AnalogItem:
    """An entry from the BÄK Verzeichnis der Analogen Bewertungen (A-Ziffer)."""

    code: str  # canonical e.g. "A 36", "A 1387.1", "A 1833a"
    description: str
    analog_refs: list[AnalogRef] = field(default_factory=list)
    total_points: int | None = None
    rate_frame: str = "standard"  # "standard", "reduced", "lab", "fixed_1_0"
    notes: str = ""
    source: str = "BÄK Verzeichnis der Analogen Bewertungen (Stand 2020)"
    source_url: str = ""


@dataclass
class Abrechnungsempfehlung:
    """An official BÄK Abrechnungsempfehlung / recent Analogbewertung (2020–2026)."""

    slug: str
    title: str
    published_date: str  # YYYY-MM-DD or YYYY-MM if detected
    category: str
    source_url: str
    summary: str
    full_text: str
    referenced_codes: list[str] = field(default_factory=list)


# Decomposed umlaut fixes from the Deutscher Ärzte-Verlag PDF font encoding
_UMLAUT_MAP = {
    "¨a": "ä",
    "¨o": "ö",
    "¨u": "ü",
    "¨A": "Ä",
    "¨O": "Ö",
    "¨U": "Ü",
    "a¨": "ä",
    "o¨": "ö",
    "u¨": "ü",
    "A¨": "Ä",
    "O¨": "Ö",
    "U¨": "Ü",
}

_RE_ANALOG_LINE = re.compile(
    r"^(?:plus\s+)?(?:analog\s+)?(?:(?:(\d+(?:,\d+)?)\s*(?:×|x|\*)?\s*)?(?:Nrn?\.?\s*)?(\d{1,4}[a-z]?)(\*?))(?:\s*(.*))?$",
    re.IGNORECASE,
)


def _fix_pdf_text(text: str) -> str:
    """Normalize decomposed umlauts, GOÄ spelling, soft hyphens, and line-wrap hyphenation."""
    s = text.replace("\u00ad", "").replace("\ufffd", "")
    # Fix "GO ¨A" / "GOA¨" / "GO ¨A" -> "GOÄ"
    s = re.sub(r"GO\s*¨A|GOA\s*¨", "GOÄ", s)
    for bad, good in _UMLAUT_MAP.items():
        s = s.replace(bad, good)
    # Fix stray space before umlaut after combining diaeresis
    s = re.sub(r"¨\s+([aouAOU])", lambda m: _UMLAUT_MAP["¨" + m.group(1)], s)
    # Fix "Uber" when diaeresis drifted to end of line
    s = s.replace("Uberschwellige", "Überschwellige").replace("Uberwachung", "Überwachung")
    # Remove trailing dot leaders
    s = re.sub(r"(?:\s*\.)\s*(?:\.\s*){2,}$", "", s)
    return s


def _join_wrapped_lines(lines: list[str]) -> str:
    """Join German wrapped lines cleanly, removing line-break hyphens while preserving real hyphens."""
    out: list[str] = []
    for raw in lines:
        line = _fix_pdf_text(raw).strip()
        if not line:
            continue
        if out and out[-1].endswith("-") and not out[-1].endswith(" -"):
            prev = out[-1]
            # Keep hyphen before uppercase/compound continuations like "EKG-Kontrolle", "und/-oder", "H2-Atemtest"
            if line[0].islower() and not prev.endswith(("und-", "oder-", "bzw.-")):
                out[-1] = prev[:-1] + line
            else:
                out[-1] = prev + line
        else:
            out.append(line)
    return " ".join(out)


def _parse_analog_ref_line(line: str, pts_tokens: list[str]) -> AnalogRef | None:
    """Parse an 'analog Nr. 33', 'plus Nr. 687', or 'analog 6 5855*' line."""
    clean = _fix_pdf_text(line).strip()
    clean = re.sub(r"[\s.]+$", "", clean).strip()
    if not re.match(r"^(?:analog|plus)\b", clean, re.IGNORECASE):
        return None

    single_factor = "einfachsatz" in clean.lower()
    reduced = "*" in clean

    # Match optional multiplier before Nr. / code: e.g. "analog 6 5855*", "analog 3,5 5855*", "analog 1,75 Nr. 5855*"
    m_mult = re.search(
        r"(?:analog|plus)\s+(?:analog\s+)?(\d+(?:,\d+)?)\s+(?:×\s*)?(?:Nrn?\.?\s*)?(\d{1,4}[a-z]?)\*?",
        clean,
        re.IGNORECASE,
    )
    m_simple = re.search(
        r"(?:analog|plus)\s+(?:analog\s+)?(?:Nrn?\.?\s*)(\d{1,4}[a-z]?)\*?",
        clean,
        re.IGNORECASE,
    )

    multiplier = 1.0
    ziffer = ""
    if m_mult:
        multiplier = float(m_mult.group(1).replace(",", "."))
        ziffer = m_mult.group(2)
    elif m_simple:
        ziffer = m_simple.group(1)
    else:
        return None

    # Extract qualifier text after code
    qualifier = ""
    if "je sitzung" in clean.lower():
        qualifier = "je Sitzung"
    elif single_factor:
        qualifier = "Einfachsatz"

    # Parse points from column 3 tokens on same y-band
    points: int | None = None
    int_tokens = [int(t) for t in pts_tokens if re.match(r"^\d{2,5}$", t)]
    if int_tokens:
        points = int_tokens[-1]

    return AnalogRef(
        ziffer=normalize_ziffer(ziffer),
        multiplier=multiplier,
        single_factor_only=single_factor,
        reduced_frame=reduced,
        qualifier=qualifier,
        points=points,
    )


def parse_baek_analog_pdf(
    pdf_path: str | Path,
    source_url: str = "",
) -> list[AnalogItem]:
    """Parse the official BÄK 'Verzeichnis der Analogen Bewertungen' PDF into AnalogItem records."""
    doc = pymupdf.open(str(pdf_path))

    # Collect visual rows across all 17 pages: each row has (nr_col, text_col, pts_col)
    visual_rows: list[tuple[str, str, list[str], bool]] = []  # (nr, desc_line, pts_tokens, is_lab_page)

    for page in doc:
        page_text = page.get_text("text")
        is_lab_page = "1,15fach" in page_text or "Basistarif Labor" in page_text

        words = page.get_text("words")  # (x0, y0, x1, y1, word, block, line, word_no)
        # Filter body area (exclude top header y<102 and bottom footer/footnotes)
        # Find where footnotes start if any ("* Reduzierter" or "Analoge Bewertungen")
        footer_y = 605.0
        for w in words:
            if w[1] > 500 and (
                w[4] in {"*Reduzierter", "Reduzierter"}
                or (w[4] == "*" and w[0] < 45)
                or (w[4] == "Analoge" and w[1] > 600)
            ):
                footer_y = min(footer_y, w[1] - 2.0)

        body_words = [w for w in words if 102.0 <= w[1] < footer_y and w[0] < 232.0]
        if not body_words:
            continue

        # Stop if we hit the prose section "Abrechnungsempfehlungen zur GOÄ" on the last page
        if any(w[4] == "Abrechnungsempfehlungen" and w[1] < 130 for w in body_words):
            break

        # Group words into y-lines (tolerance ~3.5 pt)
        body_words.sort(key=lambda w: (round(w[1] / 3.5), w[0]))
        y_groups: list[list[tuple[Any, ...]]] = []
        for w in body_words:
            if not y_groups or abs(w[1] - y_groups[-1][0][1]) > 3.8:
                y_groups.append([w])
            else:
                y_groups[-1].append(w)

        for grp in y_groups:
            grp.sort(key=lambda w: w[0])
            nr_words = [w[4] for w in grp if w[0] < 58.0]
            txt_words = [w[4] for w in grp if 58.0 <= w[0] < 192.0]
            pts_words = [w[4] for w in grp if 192.0 <= w[0] < 232.0]

            nr_str = _fix_pdf_text(" ".join(nr_words)).strip()
            txt_str = _fix_pdf_text(" ".join(txt_words)).strip()
            pts_list = [_fix_pdf_text(p).strip() for p in pts_words if _fix_pdf_text(p).strip()]

            # Skip stray footnote lines
            if txt_str.startswith(("Reduzierter Gebührenrahmen", "1,0fach (", "1,38fach (", "0,9fach (")):
                continue
            if nr_str.startswith(("*", "**", "***")) and not re.match(r"^A\s*\d", nr_str):
                continue

            visual_rows.append((nr_str, txt_str, pts_list, is_lab_page))

    doc.close()

    # Segment visual rows into entries starting whenever nr_str matches A-code
    re_a_code = re.compile(r"^A\s*\d+(?:\.\d+)?[a-z]?\*?$")
    raw_entries: list[tuple[str, bool, list[tuple[str, list[str]]], bool]] = []
    cur_code: str | None = None
    cur_reduced = False
    cur_lines: list[tuple[str, list[str]]] = []
    cur_lab_page = False

    for nr_str, txt_str, pts_list, is_lab_page in visual_rows:
        if nr_str and re_a_code.match(nr_str):
            if cur_code is not None:
                raw_entries.append((cur_code, cur_reduced, cur_lines, cur_lab_page))
            cur_reduced = nr_str.endswith("*")
            cur_code = normalize_ziffer(nr_str.rstrip("*"))
            cur_lines = [(txt_str, pts_list)]
            cur_lab_page = is_lab_page
        elif cur_code is not None:
            cur_lines.append((txt_str, pts_list))

    if cur_code is not None:
        raw_entries.append((cur_code, cur_reduced, cur_lines, cur_lab_page))

    # Parse each entry into AnalogItem
    items_by_code: dict[str, AnalogItem] = {}
    for code, is_reduced, lines_with_pts, is_lab_page in raw_entries:
        desc_lines: list[str] = []
        note_lines: list[str] = []
        analog_refs: list[AnalogRef] = []
        seen_analog = False
        pending_qualifier = ""

        # Handle multi-line points (e.g. "6" on one y-line and "6900" on next y-line for A 5860)
        for idx, (line, pts_list) in enumerate(lines_with_pts):
            if not line and not pts_list:
                continue

            # Check if this line is an analog/plus line
            ref = _parse_analog_ref_line(line, pts_list)
            if ref is not None:
                # Look ahead one line if points appeared on the next line (like A 5860: "6" then "6900")
                if ref.points is None and idx + 1 < len(lines_with_pts):
                    next_pts = lines_with_pts[idx + 1][1]
                    ints = [int(t) for t in next_pts if re.match(r"^\d{2,5}$", t)]
                    if ints:
                        ref.points = ints[-1]
                if pending_qualifier and not ref.qualifier:
                    ref.qualifier = pending_qualifier
                    pending_qualifier = ""
                analog_refs.append(ref)
                seen_analog = True
                continue

            if not seen_analog:
                if line:
                    desc_lines.append(line)
            else:
                # Special case like A 7015: "für die Untersuchung des anderen Auges in der gleichen Sitzung"
                # right before "analog Nr. 420"
                if (
                    line
                    and idx + 1 < len(lines_with_pts)
                    and re.match(r"^(?:analog|plus)\b", lines_with_pts[idx + 1][0], re.IGNORECASE)
                ):
                    pending_qualifier = (pending_qualifier + " " + line).strip()
                elif (
                    line
                    and idx + 2 < len(lines_with_pts)
                    and re.match(r"^(?:analog|plus)\b", lines_with_pts[idx + 2][0], re.IGNORECASE)
                    and len(line) < 60
                ):
                    pending_qualifier = (pending_qualifier + " " + line).strip()
                elif line:
                    note_lines.append(line)

        description = _join_wrapped_lines(desc_lines).rstrip(", ")
        notes = _join_wrapped_lines(note_lines)

        # Compute total points (sum of component points * multiplier if available)
        total_pts: int | None = None
        if analog_refs and all(r.points is not None for r in analog_refs):
            # If A 7015 has alternative "other eye" ref, primary points is first ref; otherwise sum
            if code == "A 7015":
                total_pts = analog_refs[0].points
            else:
                total_pts = int(round(sum((r.points or 0) * r.multiplier for r in analog_refs)))

        # Determine rate frame
        num_part = int(re.search(r"\d+", code).group(0))  # type: ignore[union-attr]
        if is_lab_page and 3500 <= num_part <= 4799:
            rate_frame = "lab"
        elif is_reduced or any(r.reduced_frame for r in analog_refs):
            rate_frame = "reduced"
        else:
            rate_frame = "standard"

        items_by_code[code] = AnalogItem(
            code=code,
            description=description,
            analog_refs=analog_refs,
            total_points=total_pts,
            rate_frame=rate_frame,
            notes=notes,
            source="BÄK Verzeichnis der Analogen Bewertungen (Zentraler Konsultationsausschuss, Stand 2020)",
            source_url=source_url,
        )

    return list(items_by_code.values())


def extract_aktuell_pdf_links(html_text: str) -> list[dict[str, str]]:
    """Extract PDF links and titles from BÄK's 'Aktuelle Abrechnungsempfehlungen' HTML page."""
    soup = BeautifulSoup(html_text, "html.parser")
    main = soup.find("main") or soup
    seen: set[str] = set()
    results: list[dict[str, str]] = []

    for a in main.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href.lower().endswith(".pdf"):
            continue
        url = href if href.startswith("http") else f"{BAEK_BASE_URL}{href}"
        if url in seen:
            continue
        seen.add(url)

        title = " ".join(a.get_text(" ", strip=True).split())
        if not title or len(title) < 4:
            title = Path(href).stem.replace("_", " ").replace("-", " ")

        # Try to extract publication date from filename (YYYY-MM-DD, YYYY_MM_DD, MM.YYYY, MonthYYYY)
        fname = Path(href).name
        pub_date = ""
        m_iso = re.search(r"(20\d{2})[-_](\d{2})(?:[-_](\d{2}))?", fname)
        m_my = re.search(r"(\d{2})\.(20\d{2})", fname)
        m_month = re.search(
            r"(Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\s*(20\d{2})",
            fname,
            re.IGNORECASE,
        )
        month_map = {
            "januar": "01",
            "februar": "02",
            "märz": "03",
            "april": "04",
            "mai": "05",
            "juni": "06",
            "juli": "07",
            "august": "08",
            "september": "09",
            "oktober": "10",
            "november": "11",
            "dezember": "12",
        }
        if m_iso:
            pub_date = f"{m_iso.group(1)}-{m_iso.group(2)}" + (
                f"-{m_iso.group(3)}" if m_iso.group(3) else ""
            )
        elif m_my:
            pub_date = f"{m_my.group(2)}-{m_my.group(1)}"
        elif m_month:
            pub_date = f"{m_month.group(2)}-{month_map[m_month.group(1).lower()]}"

        slug = re.sub(r"[^a-z0-9]+", "-", Path(href).stem.lower()).strip("-")
        results.append(
            {
                "slug": slug,
                "title": title,
                "published_date": pub_date,
                "source_url": url,
            }
        )

    return results


def parse_empfehlung_pdf(
    pdf_path: str | Path,
    slug: str,
    title: str,
    published_date: str,
    source_url: str,
) -> Abrechnungsempfehlung:
    """Extract clean text, summary, and referenced GOÄ codes from a BÄK Abrechnungsempfehlung PDF."""
    doc = pymupdf.open(str(pdf_path))
    pages_text: list[str] = []
    for page in doc:
        txt = _fix_pdf_text(page.get_text("text"))
        if txt.strip():
            pages_text.append(txt.strip())
    doc.close()

    full_text = "\n\n".join(pages_text)
    # Clean excessive blank lines
    full_text = re.sub(r"\n{3,}", "\n\n", full_text).strip()

    # Infer a concise summary from the first ~500 chars
    flat = " ".join(full_text.split())
    summary = flat[:450] + ("…" if len(flat) > 450 else "")

    # Infer category from title/content
    low = (title + " " + summary).lower()
    if any(k in low for k in ("psychotherap", "psychisch")):
        category = "Psychotherapie / Psychiatrie (G)"
    elif any(k in low for k in ("auge", "oct", "linse", "kohärenztomographie")):
        category = "Augenheilkunde (I)"
    elif any(k in low for k in ("telemed", "telemonitor", "elektronischen patienten")):
        category = "Telemedizin / Digital (B/F)"
    elif any(k in low for k in ("hno", "vemp")):
        category = "HNO-Heilkunde (J)"
    elif any(k in low for k in ("echo", "doppler", "ffr", "speckle", "endoskop", "sonograph")):
        category = "Innere Medizin / Sonographie / Endoskopie (C/F)"
    elif any(k in low for k in ("ct", "lungenkrebs", "röntgen", "strahl")):
        category = "Radiologie / Strahlendiagnostik (O)"
    elif "organspende" in low:
        category = "Organspende / Chirurgie"
    else:
        category = "Allgemeine Abrechnungsempfehlung"

    # Extract referenced GOÄ codes
    refs = set(extract_referenced_codes(full_text))
    # Also catch "Nr. 808 analog" / "GOÄ-Nr. 1234" / "A 812"
    for m in re.finditer(r"\b(?:GOÄ[-\s]*)?(?:Nr\.?|Nummer)\s*(\d{1,4}[a-z]?)\b", full_text, re.I):
        refs.add(normalize_ziffer(m.group(1)))
    for m in re.finditer(r"\bA\s*(\d{1,4}(?:\.\d+)?[a-z]?)\b", full_text):
        refs.add(normalize_ziffer(f"A {m.group(1)}"))

    return Abrechnungsempfehlung(
        slug=slug,
        title=title,
        published_date=published_date,
        category=category,
        source_url=source_url,
        summary=summary,
        full_text=full_text,
        referenced_codes=sorted(refs),
    )
