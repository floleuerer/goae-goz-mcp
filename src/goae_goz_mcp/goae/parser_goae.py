"""Parser for the official German GOÄ XML from gesetze-im-internet.de (go__1982/xml.zip)."""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .constants import (
    LAB_EXTRA_CODES,
    SECTION_A_REDUCED_CODES,
    SINGLE_FACTOR_SECTION_CODES,
)

# Regex patterns for structure detection
RE_CODE = re.compile(
    r"^(?:"
    r"[A-HJ]"  # Zuschläge A–H, J (note: no I in Zuschläge)
    r"|K\s*[12]"  # K 1, K 2
    r"|\d{1,4}[a-z]?(?:\.H\d?)?"  # 1, 250a, 3541.H, 3562.H1, 5855
    r")$"
)
RE_SECTION_HEAD = re.compile(r"^([A-P])\.\s*(.*)$")
RE_SUBSECTION_HEAD = re.compile(r"^([IVX]+)\.\s*(.*)$")
RE_SUBGROUP_NUM = re.compile(r"^(\d+)\.\s+(.+)$")
RE_DOT_LEADERS = re.compile(r"(?:\s*\.){3,}\s*$")
RE_SINGLE_FACTOR_NOTE = re.compile(
    r"nur\s+mit\s+dem\s+einfachen\s+Gebührensatz|einfachen\s+Satz\s+berechnungsfähig",
    re.IGNORECASE,
)
RE_EXCLUSION_SIGNAL = re.compile(
    r"nicht\s+(?:nebeneinander|neben|zusammen\s+mit|berechnungsfähig)"
    r"|sind\s+die\s+Leistungen\s+nach\s+den\s+Nummern?"
    r"|ist\s+die\s+Leistung\s+nach\s+Nummer"
    r"|anstelle\s+oder\s+neben",
    re.IGNORECASE,
)
RE_CODE_MENTION = re.compile(
    r"(?:Nummern?|Nrn?\.?)\s+([0-9a-zA-Z,\s\.]+?(?:bis|und|oder|und/oder)[^.;:]*|\d{1,4}[a-z]?)",
    re.IGNORECASE,
)


@dataclass
class GoaeMetadata:
    jurabk: str = "GOÄ 1982"
    amtabk: str = "GOÄ"
    title: str = "Gebührenordnung für Ärzte"
    ausfertigung_datum: str = ""
    fundstelle: str = ""
    stand: str = ""


@dataclass
class GoaeParagraph:
    number: str  # e.g. "§ 5", "§ 5a", "§ 12"
    title: str
    text: str
    sort_order: int


@dataclass
class GoaeSection:
    section_code: str  # A..P
    subsection_code: str  # "" or I..XVI
    title: str
    code_range: str
    sort_order: int


@dataclass
class GoaeSectionRule:
    section_code: str
    subsection_code: str
    heading: str
    text: str


@dataclass
class GoaeZiffer:
    number: str  # normalized canonical number, e.g. "1", "250a", "K 1", "3562.H1"
    base_number: str  # without .H1/.H suffix, e.g. "3562"
    h_marker: str  # "", "H", "H1", "H2", "H3", "H4"
    description: str
    points: int | None  # None only for variable/percentage codes like Nr. 441
    section_code: str
    section_title: str
    subsection_code: str
    subsection_title: str
    katalog_header: str  # Parent Katalog header in section M, if any
    rate_frame: str  # "standard", "reduced", "lab", "fixed_1_0"
    notes: list[str] = field(default_factory=list)
    referenced_codes: list[str] = field(default_factory=list)


@dataclass
class ParsedGoae:
    metadata: GoaeMetadata
    paragraphs: list[GoaeParagraph]
    sections: list[GoaeSection]
    section_rules: list[GoaeSectionRule]
    ziffern: list[GoaeZiffer]
    warnings: list[str] = field(default_factory=list)


def _clean_text(text: str) -> str:
    return " ".join(text.split()).strip()


def _strip_dot_leaders(text: str) -> str:
    cleaned = RE_DOT_LEADERS.sub("", text).strip()
    return cleaned.rstrip(".").strip() if cleaned.endswith("..") else cleaned


def normalize_ziffer(raw: str) -> str:
    """Normalize GOÄ Ziffer string (e.g. 'K1' -> 'K 1', '3541. H' -> '3541.H', 'Nr. 1' -> '1')."""
    s = _clean_text(raw)
    s = re.sub(r"^(?:Nr\.?|Nummer|Ziffer|GOÄ)\s*", "", s, flags=re.IGNORECASE).strip()
    # Normalize K1 / K2 -> K 1 / K 2
    m_k = re.match(r"^K\s*([12])$", s, re.IGNORECASE)
    if m_k:
        return f"K {m_k.group(1)}"
    # Normalize 3541. H -> 3541.H
    s = re.sub(r"\.\s*(H\d?)$", r".\1", s, flags=re.IGNORECASE)
    # Normalize A 36 / A36 -> A 36 (for analog codes)
    m_a = re.match(r"^A\s*(\d+(?:\.\d+)?[a-z]?)\*?$", s, re.IGNORECASE)
    if m_a:
        return f"A {m_a.group(1)}"
    # Single-letter Zuschlag A-H, J
    if re.match(r"^[A-HJ]$", s, re.IGNORECASE):
        return s.upper()
    return s


def extract_referenced_codes(text: str) -> list[str]:
    """Extract GOÄ code numbers (including expanded small ranges) mentioned in billing notes."""
    found: set[str] = set()
    # Expand ranges like "Nummern 5 bis 8" or "410 bis 418"
    for m in re.finditer(r"\b(\d{1,4})\s+bis\s+(\d{1,4})\b", text):
        start, end = int(m.group(1)), int(m.group(2))
        if 0 < end - start <= 150:
            for n in range(start, end + 1):
                found.add(str(n))
        else:
            found.add(str(start))
            found.add(str(end))

    # Extract individual numbers after Nummer/Nummern/Nr./Nrn.
    for m in re.finditer(
        r"(?:Nummern?|Nrn?\.?)\s+([0-9a-zA-Z,\s/undoder]+?)(?=[.;:()\[\]]|\s+(?:sind|ist|darf|dürfen|kann|können|nicht|neben|des|der|dieses|in|je|bei|nur|werden|wird|als|ab|für|bis\s+zum|nach|$))",
        text,
        flags=re.IGNORECASE,
    ):
        chunk = m.group(1)
        for tok in re.findall(r"\b\d{1,4}[a-z]?\b", chunk):
            found.add(tok)

    # Extract Zuschlag letters ("Buchstabe A", "Buchstaben B, C und/oder D", "K 1", "K 2")
    for m in re.finditer(r"Buchstaben?\s+([A-J,\s]+(?:und(?:/oder)?\s+[A-J])?)", text):
        for letter in re.findall(r"\b([A-HJ])\b", m.group(1)):
            found.add(letter)
    for m in re.finditer(r"\b(K\s*[12])\b", text):
        found.add(normalize_ziffer(m.group(1)))

    return sorted(found)


def _determine_rate_frame(
    number: str,
    base_number: str,
    section_code: str,
    notes: list[str],
) -> str:
    """Determine the legally binding GOÄ multiplier frame (§ 5 GOÄ)."""
    # 1. Explicit 1.0x-only Zuschläge / Ergänzungsleistungen
    if number in SINGLE_FACTOR_SECTION_CODES or base_number in SINGLE_FACTOR_SECTION_CODES:
        return "fixed_1_0"
    joined_notes = " ".join(notes)
    if RE_SINGLE_FACTOR_NOTE.search(joined_notes):
        # Make sure the note applies to THIS code (not a different code mentioned in passing)
        if (
            f"Nummer {base_number}" in joined_notes
            or f"Zuschlag nach Nummer {base_number}" in joined_notes
            or f"Buchstabe {base_number}" in joined_notes
            or "ist nur mit dem einfachen Gebührensatz" in joined_notes
        ):
            return "fixed_1_0"

    # 2. Lab (§ 5 Abs. 4): Section M or Nr. 437
    if section_code == "M" or base_number in LAB_EXTRA_CODES:
        return "lab"

    # 3. Reduced (§ 5 Abs. 3): Sections A, E, O + explicit Section A list
    if section_code in {"A", "E", "O"} or base_number in SECTION_A_REDUCED_CODES:
        return "reduced"

    # 4. Default (§ 5 Abs. 1): standard medical services (1.0 / 2.3 / 3.5)
    return "standard"


def _parse_overview_table(table: ET.Element) -> tuple[list[GoaeSection], dict[tuple[str, str], str]]:
    """Parse Table 0 (Übersicht) into ordered sections and title map."""
    sections: list[GoaeSection] = []
    title_map: dict[tuple[str, str], str] = {}
    current_section = ""
    order = 0

    for row in table.findall(".//tbody/row"):
        entries = [_clean_text("".join(e.itertext())) for e in row.findall("entry")]
        if not entries:
            continue
        code_range = entries[0] if len(entries) > 0 else ""
        # 4-entry row = main section: [range, "B.", "Grundleistungen...", page]
        # 5-entry row = subsection:   [range, "", "I.", "Allgemeine...", page]
        if len(entries) >= 3 and RE_SECTION_HEAD.match(entries[1]):
            sec_code = entries[1].rstrip(".")
            title = entries[2]
            current_section = sec_code
            order += 1
            sections.append(GoaeSection(sec_code, "", title, code_range, order))
            title_map[(sec_code, "")] = title
        elif len(entries) >= 4 and entries[1] == "" and RE_SUBSECTION_HEAD.match(entries[2]):
            sub_code = entries[2].rstrip(".")
            title = entries[3]
            order += 1
            sections.append(GoaeSection(current_section, sub_code, title, code_range, order))
            title_map[(current_section, sub_code)] = title

    return sections, title_map


def _parse_range_bounds(code_range: str) -> list[tuple[int, int]]:
    """Parse overview range strings like '1 bis 109' or '3500 bis 4787' into (low, high)."""
    m = re.match(r"^(\d+)\s+bis\s+(\d+)$", code_range.strip())
    if m:
        return [(int(m.group(1)), int(m.group(2)))]
    return []


def _build_section_lookup(sections: list[GoaeSection]) -> list[tuple[int, int, str, str]]:
    """Build numeric range -> (section_code, subsection_code) lookup from overview."""
    # Prefer subsections first, then sections
    sub_ranges: list[tuple[int, int, str, str]] = []
    sec_ranges: list[tuple[int, int, str, str]] = []
    for s in sections:
        for lo, hi in _parse_range_bounds(s.code_range):
            if s.subsection_code:
                sub_ranges.append((lo, hi, s.section_code, s.subsection_code))
            else:
                sec_ranges.append((lo, hi, s.section_code, ""))
    return sub_ranges + sec_ranges


def _lookup_section_by_code(
    base_number: str,
    ranges: list[tuple[int, int, str, str]],
    fallback_sec: str,
    fallback_sub: str,
) -> tuple[str, str]:
    """Determine (section_code, subsection_code) from official overview ranges."""
    if base_number in {"A", "B", "C", "D", "K 1"}:
        return "B", "II"
    if base_number in {"E", "F", "G", "H", "J", "K 2"}:
        return "B", "V"
    m = re.match(r"^(\d+)", base_number)
    if m:
        num = int(m.group(1))
        for lo, hi, sec, sub in ranges:
            if lo <= num <= hi:
                return sec, sub
    return fallback_sec, fallback_sub


def _extract_p_text_before_table(p_elem: ET.Element) -> tuple[list[str], list[tuple[str, ET.Element]]]:
    """Walk direct children of a <P> in document order, yielding ('text', str) and ('table', elem)."""
    events: list[tuple[str, Any]] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            txt = "\n".join(x for x in buf if x).strip()
            if txt:
                events.append(("text", txt))
            buf.clear()

    if p_elem.text and p_elem.text.strip():
        buf.append(_clean_text(p_elem.text))

    for child in p_elem:
        if child.tag == "table":
            flush()
            events.append(("table", child))
        elif child.tag == "BR":
            pass
        elif child.tag == "DL":
            # Numbered list of Allgemeine Bestimmungen
            items: list[str] = []
            for dt, dd in zip(child.findall("DT"), child.findall("DD")):
                dt_txt = _clean_text("".join(dt.itertext()))
                dd_txt = _clean_text("".join(dd.itertext()))
                items.append(f"{dt_txt} {dd_txt}".strip())
            if items:
                buf.append("\n".join(items))
        elif child.tag == "noindex":
            pass
        else:
            txt = _clean_text("".join(child.itertext()))
            if txt:
                buf.append(txt)

        if child.tail and child.tail.strip():
            buf.append(_clean_text(child.tail))

    flush()
    return [], events


def _is_points_str(s: str) -> bool:
    return bool(re.match(r"^\d{1,5}$", s.strip()))


def _is_dm_str(s: str) -> bool:
    return bool(re.match(r"^\d[\d.,\-]*$", s.strip()))


def parse_goae_xml_bytes(xml_bytes: bytes) -> ParsedGoae:
    """Parse raw BJNR015220982.xml bytes into structured GOÄ objects."""
    root = ET.fromstring(xml_bytes)
    norms = root.findall("norm")
    if not norms:
        raise ValueError("GOÄ XML contains no <norm> elements")

    # 1. Metadata (norm 0)
    meta = GoaeMetadata()
    m0 = norms[0].find("metadaten")
    if m0 is not None:
        meta.jurabk = _clean_text(m0.findtext("jurabk") or meta.jurabk)
        meta.amtabk = _clean_text(m0.findtext("amtabk") or meta.amtabk)
        meta.title = _clean_text(m0.findtext("langue") or meta.title)
        meta.ausfertigung_datum = _clean_text(m0.findtext("ausfertigung-datum") or "")
        fs = m0.find("fundstelle")
        if fs is not None:
            meta.fundstelle = _clean_text(" ".join(fs.itertext()))
        stands = [_clean_text(" ".join(st.itertext())) for st in m0.findall("standangabe")]
        meta.stand = " | ".join(s for s in stands if s)

    # 2. Paragraphs (§ 1 .. § 14)
    paragraphs: list[GoaeParagraph] = []
    anlage_norm: ET.Element | None = None
    p_order = 0
    for norm in norms[1:]:
        enbez = _clean_text(norm.findtext(".//enbez") or "")
        titel = _clean_text(norm.findtext(".//titel") or "")
        if enbez == "Anlage":
            anlage_norm = norm
            continue
        if enbez.startswith("§"):
            p_order += 1
            content = norm.find(".//Content")
            parts: list[str] = []
            if content is not None:
                for p in content.findall("P"):
                    t = _clean_text("".join(p.itertext()))
                    if t:
                        parts.append(t)
            paragraphs.append(
                GoaeParagraph(
                    number=enbez,
                    title=titel,
                    text="\n\n".join(parts),
                    sort_order=p_order,
                )
            )

    if anlage_norm is None:
        raise ValueError("GOÄ XML missing 'Anlage' norm")

    anlage_content = anlage_norm.find(".//Content")
    if anlage_content is None:
        raise ValueError("GOÄ XML 'Anlage' missing <Content>")

    all_tables = anlage_content.findall(".//table")
    if not all_tables:
        raise ValueError("GOÄ XML 'Anlage' contains no tables")

    # 3. Overview Table (Table 0)
    sections, section_titles = _parse_overview_table(all_tables[0])
    section_ranges = _build_section_lookup(sections)

    # 4. Walk Anlage <P> blocks in document order
    section_rules: list[GoaeSectionRule] = []
    ziffern: list[GoaeZiffer] = []
    warnings: list[str] = []

    current_sec = "A"
    current_sub = ""
    pending_katalog_header = ""
    pending_katalog_points: int | None = None
    in_katalog = False
    pending_wrapped_ziffer: GoaeZiffer | None = None
    last_ziffer: GoaeZiffer | None = None
    first_table_seen = False

    def maybe_update_heading(text: str) -> bool:
        """Check if a short line is a section/subsection header and update state."""
        nonlocal current_sec, current_sub, in_katalog, pending_katalog_header, pending_katalog_points
        t = text.strip()
        m_sec = RE_SECTION_HEAD.match(t)
        if m_sec and len(t) < 120:
            cand = m_sec.group(1)
            if (cand, "") in section_titles:
                current_sec = cand
                current_sub = ""
                in_katalog = False
                pending_katalog_header = ""
                pending_katalog_points = None
                return True
        m_sub = RE_SUBSECTION_HEAD.match(t)
        if m_sub and len(t) < 150:
            cand = m_sub.group(1)
            if (current_sec, cand) in section_titles:
                current_sub = cand
                in_katalog = False
                pending_katalog_header = ""
                pending_katalog_points = None
                return True
        return False

    for p_elem in anlage_content.findall("P"):
        _, events = _extract_p_text_before_table(p_elem)
        for kind, payload in events:
            if kind == "text":
                lines = [ln.strip() for ln in payload.splitlines() if ln.strip()]
                rule_lines: list[str] = []
                heading = "Allgemeine Bestimmungen"
                for ln in lines:
                    if maybe_update_heading(ln):
                        continue
                    if ln in {"Allgemeine Bestimmungen", "Allgemeine Bestimmung"}:
                        heading = ln
                        continue
                    # Check if a line starts with a section heading followed by text
                    m_sec_inline = re.match(r"^([A-P])\.\s+([^\n]+)$", ln)
                    if m_sec_inline and (m_sec_inline.group(1), "") in section_titles:
                        sec_title = section_titles[(m_sec_inline.group(1), "")]
                        if ln.startswith(f"{m_sec_inline.group(1)}. {sec_title}"):
                            current_sec = m_sec_inline.group(1)
                            current_sub = ""
                            rest = ln[len(f"{current_sec}. {sec_title}") :].strip()
                            if rest:
                                rule_lines.append(rest)
                            continue
                    # Check if line is purely a numbered subgroup header like "1. Skelett"
                    if RE_SUBGROUP_NUM.match(ln) and len(ln) < 70 and not ln.endswith("."):
                        heading = ln
                        continue
                    rule_lines.append(ln)

                if rule_lines:
                    rule_text = "\n".join(rule_lines).strip()
                    if rule_text and rule_text != "Nummer Leistung Punktzahl Gebühr in DM":
                        section_rules.append(
                            GoaeSectionRule(
                                section_code=current_sec,
                                subsection_code=current_sub,
                                heading=heading,
                                text=rule_text,
                            )
                        )
                continue

            # Table event
            table = payload
            if not first_table_seen:
                first_table_seen = True
                continue  # Skip Table 0 (already parsed as Übersicht)

            tgroup = table.find("tgroup")
            ncols = int(tgroup.attrib.get("cols", "4")) if tgroup is not None else 4

            for row in table.findall(".//tbody/row"):
                raw_entries = [_clean_text("".join(e.itertext())) for e in row.findall("entry")]
                if not any(raw_entries):
                    continue

                # Skip repeated table headers inside tbody
                if raw_entries[:2] == ["Nummer", "Leistung"]:
                    continue

                # Normalize 5-column tables where column 0 is empty padding
                if ncols == 5 and len(raw_entries) == 5 and raw_entries[0] == "":
                    entries = raw_entries[1:]
                else:
                    entries = raw_entries

                # Case A: Check for section / subsection heading row inside table
                non_empty = [x for x in entries if x]
                if len(non_empty) == 1:
                    txt = non_empty[0]
                    if maybe_update_heading(txt):
                        continue
                    if txt.lower() == "katalog":
                        in_katalog = True
                        continue
                    # Could be a subheading (e.g. "M I. ...", "1. Skelett") or a code note
                    if last_ziffer is not None and not (
                        RE_SUBGROUP_NUM.match(txt) and len(txt) < 60 and not txt.endswith(".")
                    ):
                        # Distinguish between Allgemeine Bestimmung inline vs code note
                        if txt in {"Allgemeine Bestimmung", "Allgemeine Bestimmungen"}:
                            continue
                        if txt.startswith("Allgemeine Bestimmung"):
                            section_rules.append(
                                GoaeSectionRule(current_sec, current_sub, "Allgemeine Bestimmungen", txt)
                            )
                            continue
                        last_ziffer.notes.append(txt)
                    continue

                # Case B: Two non-empty cells could be ["E.", "Physikalisch-medizinische Leistungen"]
                # OR ["IV.", "Visiten, ..."] OR a Katalog child row ["3504", "Erythrozyten"]
                # OR a wrapped code row ["K 1", "Zuschlag ..."] OR Nr. 441 ["441", "Zuschlag ..."]
                if len(non_empty) == 2 and (
                    (RE_SECTION_HEAD.match(non_empty[0]) and (non_empty[0].rstrip("."), "") in section_titles)
                    or (
                        RE_SUBSECTION_HEAD.match(non_empty[0])
                        and (current_sec, non_empty[0].rstrip(".")) in section_titles
                    )
                ):
                    if RE_SECTION_HEAD.match(non_empty[0]):
                        current_sec = non_empty[0].rstrip(".")
                        current_sub = ""
                    else:
                        current_sub = non_empty[0].rstrip(".")
                    in_katalog = False
                    pending_katalog_header = ""
                    pending_katalog_points = None
                    continue

                # Case C: Katalog group header row: [desc, points, dm] (3 cells, col1-2 spanned)
                if (
                    len(entries) == 3
                    and not RE_CODE.match(entries[0])
                    and _is_points_str(entries[1])
                    and _is_dm_str(entries[2])
                ):
                    pending_katalog_header = _strip_dot_leaders(entries[0])
                    pending_katalog_points = int(entries[1])
                    in_katalog = True
                    continue

                # Case D: Wrapped continuation row (e.g. second line of K 1): ['', '4. Lebensjahr', '120', '13,68']
                if (
                    pending_wrapped_ziffer is not None
                    and len(entries) >= 3
                    and entries[0] == ""
                    and _is_points_str(entries[2])
                ):
                    cont = _strip_dot_leaders(entries[1])
                    if cont:
                        pending_wrapped_ziffer.description = (
                            f"{pending_wrapped_ziffer.description} {cont}".strip()
                        )
                    pending_wrapped_ziffer.points = int(entries[2])
                    pending_wrapped_ziffer = None
                    continue

                # Case E: Standard 4-column code row: [code, desc, points, dm]
                if len(entries) >= 3 and RE_CODE.match(entries[0]):
                    raw_code = entries[0]
                    norm_code = normalize_ziffer(raw_code)
                    desc = _strip_dot_leaders(entries[1])
                    pts_str = entries[2] if len(entries) > 2 else ""

                    base_num = re.sub(r"\.H\d?$", "", norm_code)
                    h_match = re.search(r"\.(H\d?)$", norm_code)
                    h_marker = h_match.group(1) if h_match else ""

                    sec_c, sub_c = _lookup_section_by_code(
                        base_num, section_ranges, current_sec, current_sub
                    )
                    current_sec = sec_c or current_sec
                    if sub_c:
                        current_sub = sub_c

                    points: int | None
                    k_header = ""
                    if _is_points_str(pts_str):
                        points = int(pts_str)
                        in_katalog = False
                        pending_katalog_header = ""
                        pending_katalog_points = None
                    elif in_katalog and pending_katalog_points is not None:
                        points = pending_katalog_points
                        k_header = pending_katalog_header
                    else:
                        points = None

                    z = GoaeZiffer(
                        number=norm_code,
                        base_number=base_num,
                        h_marker=h_marker,
                        description=desc,
                        points=points,
                        section_code=current_sec,
                        section_title=section_titles.get((current_sec, ""), ""),
                        subsection_code=current_sub,
                        subsection_title=section_titles.get((current_sec, current_sub), ""),
                        katalog_header=k_header,
                        rate_frame="standard",
                    )
                    ziffern.append(z)
                    last_ziffer = z
                    if points is None and not in_katalog:
                        pending_wrapped_ziffer = z
                    else:
                        pending_wrapped_ziffer = None
                    continue

                # Case F: Lab Katalog header that appeared in 4 cells with empty col0: ['', desc, pts, dm]
                if (
                    len(entries) >= 3
                    and entries[0] == ""
                    and entries[1]
                    and _is_points_str(entries[2])
                    and current_sec == "M"
                ):
                    pending_katalog_header = _strip_dot_leaders(entries[1])
                    pending_katalog_points = int(entries[2])
                    in_katalog = True
                    continue

                # Case G: Fallback note or subheading row (e.g. col0 == '' and col1 has text)
                if len(entries) >= 2 and entries[0] == "" and entries[1] and not any(entries[2:]):
                    txt = entries[1]
                    if txt.lower() == "katalog":
                        in_katalog = True
                        continue
                    if last_ziffer is not None:
                        last_ziffer.notes.append(txt)
                    continue

                # Case H: Track any unhandled row as a warning for auditability
                warnings.append(f"Unhandled table row in section {current_sec}/{current_sub}: {raw_entries}")

    # Finalize rate frames & referenced codes for all Ziffern
    for z in ziffern:
        z.rate_frame = _determine_rate_frame(z.number, z.base_number, z.section_code, z.notes)
        ref_set: set[str] = set()
        for note in z.notes:
            for c in extract_referenced_codes(note):
                if c != z.base_number and c != z.number:
                    ref_set.add(c)
        z.referenced_codes = sorted(ref_set)

    return ParsedGoae(
        metadata=meta,
        paragraphs=paragraphs,
        sections=sections,
        section_rules=section_rules,
        ziffern=ziffern,
        warnings=warnings,
    )


def parse_goae_xml_zip(zip_path: str | Path) -> ParsedGoae:
    """Parse a downloaded go__1982/xml.zip file."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        xml_names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        if not xml_names:
            raise ValueError(f"No .xml file found inside {zip_path}")
        return parse_goae_xml_bytes(zf.read(xml_names[0]))
