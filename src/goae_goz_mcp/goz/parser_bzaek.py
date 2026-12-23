"""Parsers for the official BZÄK Analogliste (§ 6 Abs. 1 GOZ) and Beratungsforum resolutions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from .constants import BZAEK_ANALOG_URL, BZAEK_BASE_URL
from .parser_goz import extract_referenced_goz_codes


@dataclass
class BzaekAnalogItem:
    """One recognized § 6 Abs. 1 GOZ analog dental procedure from the official BZÄK Analogliste."""

    item_id: str  # e.g. "A-01", "C-12"
    section_code: str  # A..H, J, K
    section_title: str
    description: str
    referenced_codes: list[str] = field(default_factory=list)
    source: str = "BZÄK-Katalog selbstständiger zahnärztlicher gemäß § 6 Abs. 1 GOZ analog zu berechnender Leistungen"
    source_url: str = BZAEK_ANALOG_URL


@dataclass
class BeratungsforumBeschluss:
    """One official resolution of the Beratungsforum für Gebührenordnungsfragen (BZÄK / PKV / Beihilfe)."""

    slug: str
    beschluss_nr: str  # e.g. "01", "42"
    category: str
    title: str
    summary: str
    full_text: str
    source_url: str
    referenced_codes: list[str] = field(default_factory=list)


def _clean_html_text(elem) -> str:
    """Extract text without splitting inline drop-cap spans (like '<span>A</span>nwendung')."""
    # Replace <br> with spaces, preserve inline span joins
    raw = elem.get_text("", strip=False)
    return " ".join(raw.replace("\u00a0", " ").split()).strip()


def parse_bzaek_analog_html(
    html_text: str,
    source_url: str = BZAEK_ANALOG_URL,
) -> list[BzaekAnalogItem]:
    """Parse all section tables (A–K) from BZÄK's 'Analoge Leistungen' HTML page."""
    soup = BeautifulSoup(html_text, "html.parser")
    main = soup.find("main") or soup

    items: list[BzaekAnalogItem] = []
    # Each section sits inside an accordion <li> containing heading text "Abschnitt X - Title" + <table>
    for tbl in main.find_all("table"):
        sec_code = ""
        sec_title = ""
        # Walk up to enclosing <li> or preceding heading to find "Abschnitt X - ..."
        li_parent = tbl.find_parent("li")
        if li_parent is not None:
            # Find first heading/button/a text with "Abschnitt X"
            for tag in li_parent.find_all(["h2", "h3", "h4", "button", "a", "div", "span"]):
                txt = " ".join(tag.get_text(" ", strip=True).split())
                m = re.match(r"^Abschnitt\s+([A-K])\s*[-–]\s*(.+)$", txt)
                if m and len(txt) < 120:
                    sec_code = m.group(1)
                    sec_title = m.group(2).strip()
                    break

        if not sec_code:
            prev_h = tbl.find_previous(["h2", "h3", "h4"])
            if prev_h:
                txt = " ".join(prev_h.get_text(" ", strip=True).split())
                m = re.match(r"^Abschnitt\s+([A-K])\s*[-–]\s*(.+)$", txt)
                if m:
                    sec_code = m.group(1)
                    sec_title = m.group(2).strip()

        sec_code = sec_code or "?"
        idx = 0
        for row in tbl.find_all("tr"):
            cells = row.find_all(["td", "th"])
            if not cells:
                continue
            desc = _clean_html_text(cells[0])
            if not desc or desc.lower() in {"leistung", "analogleistung"}:
                continue
            idx += 1
            items.append(
                BzaekAnalogItem(
                    item_id=f"{sec_code}-{idx:03d}",
                    section_code=sec_code,
                    section_title=sec_title,
                    description=desc,
                    referenced_codes=extract_referenced_goz_codes(desc),
                    source_url=source_url,
                )
            )

    return items


def parse_beratungsforum_list_page(html_text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Parse one Beratungsforum listing page into resolution stubs + pagination URLs."""
    soup = BeautifulSoup(html_text, "html.parser")
    main = soup.find("main") or soup

    # Pagination links (/goz/beratungsforum-fuer-gebuehrenordnungsfragen/seite/N.html)
    page_urls: list[str] = []
    seen_pages: set[str] = set()
    for a in main.find_all("a", href=True):
        href = str(a["href"]).strip()
        if "/beratungsforum-fuer-gebuehrenordnungsfragen/seite/" in href:
            full = href if href.startswith("http") else f"{BZAEK_BASE_URL}{href}"
            if full not in seen_pages:
                seen_pages.add(full)
                page_urls.append(full)

    # Resolution cards containing link to /goz/beratungsforum/beschluss/<slug>.html
    stubs: list[dict[str, str]] = []
    seen_slugs: set[str] = set()
    for a in main.find_all("a", href=True):
        href = str(a["href"]).strip()
        m_slug = re.search(r"/beratungsforum/beschluss/([^/]+?)(?:\.html)?$", href)
        if not m_slug:
            continue
        slug = m_slug.group(1)
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)

        url = href if href.startswith("http") else f"{BZAEK_BASE_URL}{href}"
        card = a.find_parent(["article", "li", "div"])
        # Walk up if immediate div is just the button wrapper
        if card is not None and len(card.get_text(" ", strip=True)) < 40 and card.parent:
            card = card.parent

        card_text = " ".join(card.get_text(" ", strip=True).split()) if card else ""
        # Extract Beschluss Nr.
        m_nr = re.search(r"Beschluss\s*Nr\.?:\s*([0-9A-Za-z./-]+)", card_text)
        beschluss_nr = m_nr.group(1) if m_nr else ""

        # Extract heading & category inside card if present
        title = ""
        category = ""
        if card is not None:
            h = card.find(["h2", "h3", "h4"])
            if h:
                title = " ".join(h.get_text(" ", strip=True).split())
            # Category badge often precedes heading
            for el in card.find_all(["span", "p", "div"], recursive=True):
                cls = " ".join(el.get("class") or []).lower()
                if any(k in cls for k in ("cat", "kategorie", "tag", "label", "meta")):
                    t = " ".join(el.get_text(" ", strip=True).split())
                    if t and t != title and "beschluss" not in t.lower() and len(t) < 60:
                        category = t
                        break

        summary = re.sub(r"\s*zum Beschlusstext\s*$", "", card_text, flags=re.IGNORECASE).strip()
        if not title:
            title = slug.replace("-", " ").title()

        stubs.append(
            {
                "slug": slug,
                "beschluss_nr": beschluss_nr,
                "category": category,
                "title": title,
                "summary": summary,
                "source_url": url,
            }
        )

    return stubs, page_urls


def parse_beratungsforum_detail_page(
    html_text: str,
    stub: dict[str, str],
) -> BeratungsforumBeschluss:
    """Extract the full verbatim resolution text from a Beratungsforum detail page."""
    soup = BeautifulSoup(html_text, "html.parser")
    main = soup.find("main") or soup

    # Remove navigation / breadcrumbs / print buttons / scripts
    for tag in main.find_all(["nav", "script", "style", "form"]):
        tag.decompose()

    title = stub["title"]
    h1 = main.find("h1")
    if h1:
        t = " ".join(h1.get_text(" ", strip=True).split())
        if t:
            title = t

    # Extract clean paragraphs & list items
    blocks: list[str] = []
    for el in main.find_all(["h2", "h3", "p", "li", "td"]):
        txt = " ".join(el.get_text(" ", strip=True).split())
        if not txt or txt in {"zum Beschlusstext", "Zurück", "Drucken", "PDF"}:
            continue
        if not blocks or blocks[-1] != txt:
            blocks.append(txt)

    full_text = "\n\n".join(blocks).strip()
    if not full_text:
        full_text = stub["summary"]

    # Detect Beschluss Nr. from detail text if missing
    beschluss_nr = stub["beschluss_nr"]
    if not beschluss_nr:
        m_nr = re.search(r"Beschluss\s*Nr\.?:\s*([0-9A-Za-z./-]+)", full_text)
        if m_nr:
            beschluss_nr = m_nr.group(1)

    refs = extract_referenced_goz_codes(title + "\n" + full_text)

    return BeratungsforumBeschluss(
        slug=stub["slug"],
        beschluss_nr=beschluss_nr,
        category=stub["category"] or "Beratungsforum GOZ",
        title=title,
        summary=stub["summary"] or full_text[:350],
        full_text=full_text,
        source_url=stub["source_url"],
        referenced_codes=refs,
    )
