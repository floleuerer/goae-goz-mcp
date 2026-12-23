"""Parser for the official German GOZ XML from gesetze-im-internet.de (goz_1987/xml.zip)."""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .constants import SINGLE_FACTOR_CODES

RE_GOZ_CODE = re.compile(r"^\d{4}$")
RE_SECTION_ONLY = re.compile(r"^([A-L])\.$")
RE_SECTION_WITH_TITLE = re.compile(r"^([A-L])\.\s*(.+)$")
RE_SINGLE_FACTOR_NOTE = re.compile(r"nur\s+mit\s+dem\s+einfachen\s+Gebührensatz", re.IGNORECASE)


@dataclass
class GozMetadata:
    jurabk: str = "GOZ 1987"
    amtabk: str = "GOZ"
    title: str = "Gebührenordnung für Zahnärzte"
    ausfertigung_datum: str = ""
    fundstelle: str = ""
    stand: str = ""


@dataclass
class GozParagraph:
    number: str  # e.g. "§ 5", "§ 6", "§ 10"
    title: str
    text: str
    sort_order: int


@dataclass
class GozSection:
    section_code: str  # A..H, J, K, L
    title: str
    sort_order: int


@dataclass
class GozSectionRule:
    section_code: str
    heading: str
    text: str


@dataclass
class GozZiffer:
    number: str  # 4-digit GOZ code, e.g. "0010", "2197", "9010"
    description: str
    points: int | None  # None for percentage/partial codes (0120, 2230, 2240, 5050, 5060, 5240)
    section_code: str
    section_title: str
    rate_frame: str  # "standard" or "fixed_1_0"
    notes: list[str] = field(default_factory=list)
    referenced_codes: list[str] = field(default_factory=list)


@dataclass
class ParsedGoz:
    metadata: GozMetadata
    paragraphs: list[GozParagraph]
    sections: list[GozSection]
    section_rules: list[GozSectionRule]
    ziffern: list[GozZiffer]
    warnings: list[str] = field(default_factory=list)


def _clean(text: str) -> str:
    return " ".join(text.replace("\u00a0", " ").split()).strip()


def normalize_goz_code(raw: str) -> str:
    """Normalize a GOZ code (e.g. 'GOZ 0010', 'Nr. 2197', '10' -> '0010', '2197')."""
    s = _clean(raw)
    s = re.sub(r"^(?:GOZ[-\s]*)?(?:Nr\.?|Nummer|Ziffer)\s*", "", s, flags=re.IGNORECASE).strip()
    if re.match(r"^\d{1,4}$", s):
        return s.zfill(4)
    return s


def extract_referenced_goz_codes(text: str) -> list[str]:
    """Extract 4-digit GOZ codes (including expanded ranges like '0510 bis 0530') from billing notes."""
    found: set[str] = set()

    # Expand ranges like "2200 bis 2220" or "0510 bis 0530"
    for m in re.finditer(r"\b(\d{4})\s+bis\s+(\d{4})\b", text):
        lo, hi = int(m.group(1)), int(m.group(2))
        if 0 < hi - lo <= 100:
            # Step by 10 if both end in 0, otherwise step by 1? Actually just include all in range
            # matching real GOZ codes or step by 10 + endpoints
            found.add(f"{lo:04d}")
            found.add(f"{hi:04d}")
            for n in range(lo, hi + 1):
                found.add(f"{n:04d}")
        else:
            found.add(f"{lo:04d}")
            found.add(f"{hi:04d}")

    for tok in re.findall(r"\b\d{4}\b", text):
        # Ignore years like 1987, 2011, 2012 if preceded by date/BGBl context
        if tok in {"1987", "2011", "2012"} and re.search(rf"(?:BGBl|vom|v\.|\.\s*){tok}", text):
            continue
        found.add(tok)

    return sorted(found)


def _split_entry_description_and_notes(entry: ET.Element) -> tuple[str, list[str]]:
    """Split a GOZ col2 <entry> into main Leistungstext and <I> billing notes."""
    desc_parts: list[str] = []
    notes: list[str] = []

    if entry.text and entry.text.strip():
        desc_parts.append(_clean(entry.text))

    for child in entry:
        if child.tag == "I":
            # Split internal <BR/> inside <I> into separate note paragraphs
            note_buf: list[str] = []
            if child.text and child.text.strip():
                note_buf.append(_clean(child.text))
            for sub in child:
                if sub.tag == "BR":
                    if note_buf:
                        notes.append(" ".join(note_buf))
                        note_buf.clear()
                else:
                    t = _clean("".join(sub.itertext()))
                    if t:
                        note_buf.append(t)
                if sub.tail and sub.tail.strip():
                    note_buf.append(_clean(sub.tail))
            if note_buf:
                notes.append(" ".join(note_buf))
        elif child.tag == "BR":
            pass
        else:
            t = _clean("".join(child.itertext()))
            if t:
                desc_parts.append(t)

        if child.tail and child.tail.strip():
            desc_parts.append(_clean(child.tail))

    return " ".join(desc_parts).strip(), [n for n in notes if n]


def _extract_p_text(p_elem: ET.Element) -> str:
    """Extract clean readable text from a <P> element (including <DL> numbered lists)."""
    parts: list[str] = []
    if p_elem.text and p_elem.text.strip():
        parts.append(_clean(p_elem.text))
    for ch in p_elem:
        if ch.tag == "DL":
            for dt, dd in zip(ch.findall("DT"), ch.findall("DD")):
                dt_t = _clean("".join(dt.itertext()))
                dd_t = _clean("".join(dd.itertext()))
                parts.append(f"{dt_t} {dd_t}".strip())
        elif ch.tag == "BR":
            pass
        else:
            t = _clean("".join(ch.itertext()))
            if t:
                parts.append(t)
        if ch.tail and ch.tail.strip():
            parts.append(_clean(ch.tail))
    return "\n".join(parts).strip()


def parse_goz_xml_bytes(xml_bytes: bytes) -> ParsedGoz:
    """Parse raw BJNR023160987.xml bytes into structured GOZ objects."""
    root = ET.fromstring(xml_bytes)
    norms = root.findall("norm")
    if not norms:
        raise ValueError("GOZ XML contains no <norm> elements")

    # 1. Metadata
    meta = GozMetadata()
    m0 = norms[0].find("metadaten")
    if m0 is not None:
        meta.jurabk = _clean(m0.findtext("jurabk") or meta.jurabk)
        meta.amtabk = _clean(m0.findtext("amtabk") or meta.amtabk)
        meta.title = _clean(m0.findtext("langue") or meta.title)
        meta.ausfertigung_datum = _clean(m0.findtext("ausfertigung-datum") or "")
        fs = m0.find("fundstelle")
        if fs is not None:
            meta.fundstelle = _clean(" ".join(fs.itertext()))
        stands = [_clean(" ".join(st.itertext())) for st in m0.findall("standangabe")]
        meta.stand = " | ".join(s for s in stands if s)

    # 2. Paragraphs (§ 1 .. § 12)
    paragraphs: list[GozParagraph] = []
    anlage1_norm: ET.Element | None = None
    p_order = 0
    for norm in norms[1:]:
        enbez = _clean(norm.findtext(".//enbez") or "")
        titel = _clean(norm.findtext(".//titel") or "")
        if enbez == "Anlage 1":
            anlage1_norm = norm
            continue
        if enbez.startswith("§"):
            p_order += 1
            content = norm.find(".//Content")
            parts: list[str] = []
            if content is not None:
                for p in content.findall("P"):
                    t = _extract_p_text(p)
                    if t:
                        parts.append(t)
            paragraphs.append(
                GozParagraph(
                    number=enbez,
                    title=titel,
                    text="\n\n".join(parts),
                    sort_order=p_order,
                )
            )

    if anlage1_norm is None:
        raise ValueError("GOZ XML missing 'Anlage 1' norm")

    content = anlage1_norm.find(".//Content")
    if content is None:
        raise ValueError("GOZ XML 'Anlage 1' missing <Content>")

    # 3. Walk Anlage 1 children in document order
    sections: list[GozSection] = []
    section_titles: dict[str, str] = {}
    section_rules: list[GozSectionRule] = []
    ziffern: list[GozZiffer] = []
    warnings: list[str] = []

    current_sec = ""
    pending_sec_letter = ""
    sec_order = 0

    for child in content:
        if child.tag == "Title":
            t = _clean(" ".join(child.itertext()))
            if not t:
                continue
            if t in {"Allgemeine Bestimmungen", "Allgemeine Bestimmung"}:
                continue
            m_only = RE_SECTION_ONLY.match(t)
            if m_only:
                pending_sec_letter = m_only.group(1)
                continue
            if pending_sec_letter:
                current_sec = pending_sec_letter
                pending_sec_letter = ""
                sec_order += 1
                sections.append(GozSection(current_sec, t, sec_order))
                section_titles[current_sec] = t
                continue
            m_both = RE_SECTION_WITH_TITLE.match(t)
            if m_both:
                current_sec = m_both.group(1)
                sec_title = m_both.group(2).strip()
                # Fix missing space from <BR/> inside <Title> like "Erkrankungender"
                sec_title = re.sub(r"([a-zäöüß])(der|des|und)\b", r"\1 \2", sec_title)
                sec_order += 1
                sections.append(GozSection(current_sec, sec_title, sec_order))
                section_titles[current_sec] = sec_title
                continue

        elif child.tag == "P":
            rule_txt = _extract_p_text(child)
            if rule_txt and current_sec:
                section_rules.append(
                    GozSectionRule(
                        section_code=current_sec,
                        heading="Allgemeine Bestimmungen",
                        text=rule_txt,
                    )
                )

        elif child.tag == "table":
            teilleistung_prefix = ""
            last_z: GozZiffer | None = None
            for row in child.findall(".//tbody/row"):
                entries = row.findall("entry")
                if len(entries) != 3:
                    warnings.append(f"Unexpected column count ({len(entries)}) in section {current_sec}")
                    continue

                raw_num = _clean("".join(entries[0].itertext()))
                desc, notes = _split_entry_description_and_notes(entries[1])
                raw_pts = _clean("".join(entries[2].itertext()))

                # Empty number row: either "Teilleistungen..." subheader or trailing billing note (e.g. 7080/7090)
                if not raw_num:
                    full_cell = (desc + " " + " ".join(notes)).strip()
                    if full_cell.lower().startswith("teilleistungen"):
                        teilleistung_prefix = full_cell
                    elif last_z is not None and full_cell:
                        # Attach to last_z and also to any preceding code explicitly mentioned (e.g. 7080 & 7090)
                        for note_line in (notes if notes else [full_cell]):
                            last_z.notes.append(note_line)
                        if desc and notes:
                            last_z.notes.insert(len(last_z.notes) - len(notes), desc)
                        # If note mentions 7080 and 7090, attach to 7080 as well
                        for prev in reversed(ziffern[:-1]):
                            if prev.section_code != current_sec:
                                break
                            if re.search(rf"\b{re.escape(prev.number)}\b", full_cell):
                                prev.notes.append(full_cell)
                    continue

                if not RE_GOZ_CODE.match(raw_num):
                    warnings.append(f"Unrecognized GOZ code {raw_num!r} in section {current_sec}")
                    continue

                points = int(raw_pts) if raw_pts.isdigit() else None
                if teilleistung_prefix and points is None:
                    desc = f"{teilleistung_prefix} {desc}".strip()
                else:
                    teilleistung_prefix = ""

                # Determine rate frame: standard (1.0/2.3/3.5) vs fixed_1_0 (Zuschläge)
                joined_notes = " ".join(notes)
                if (
                    raw_num in SINGLE_FACTOR_CODES
                    or current_sec == "L"
                    or RE_SINGLE_FACTOR_NOTE.search(joined_notes)
                ):
                    rate_frame = "fixed_1_0"
                else:
                    rate_frame = "standard"

                z = GozZiffer(
                    number=raw_num,
                    description=desc,
                    points=points,
                    section_code=current_sec,
                    section_title=section_titles.get(current_sec, ""),
                    rate_frame=rate_frame,
                    notes=notes,
                )
                ziffern.append(z)
                last_z = z

    # Populate referenced_codes against known GOZ numbers
    valid_codes = {z.number for z in ziffern}
    for z in ziffern:
        refs: set[str] = set()
        for txt in [z.description, *z.notes]:
            for code in extract_referenced_goz_codes(txt):
                if code != z.number and code in valid_codes:
                    refs.add(code)
        z.referenced_codes = sorted(refs)

    return ParsedGoz(
        metadata=meta,
        paragraphs=paragraphs,
        sections=sections,
        section_rules=section_rules,
        ziffern=ziffern,
        warnings=warnings,
    )


def parse_goz_xml_zip(zip_path: str | Path) -> ParsedGoz:
    """Parse a downloaded goz_1987/xml.zip archive."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        xml_names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        if not xml_names:
            raise ValueError(f"No .xml file found inside {zip_path}")
        return parse_goz_xml_bytes(zf.read(xml_names[0]))
