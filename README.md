# GOÄ (Gebührenordnung für Ärzte) und GOZ (Gebührenordnung für Zahnärzte) MCP Server

Ein kostenloser, lokaler Open-Source-HTTP-[Model-Context-Protocol (MCP)](https://modelcontextprotocol.io/)-Server, der die deutschen Gebührenordnungen **GOÄ (*Gebührenordnung für Ärzte*)** und **GOZ (*Gebührenordnung für Zahnärzte*)** inklusive der offiziellen **BÄK-/BZÄK-Analogbewertungen** in **einem** Server mit klar getrennten Tool-Präfixen (`goae_*` und `goz_*`) bereitstellt. Entwickelt mit `uv` und dem offiziellen Python-SDK [`mcp>=2.0`](https://github.com/modelcontextprotocol/python-sdk).

## Datenquellen

Alle Daten werden lokal direkt aus den amtlichen und Kammer-Quellen heruntergeladen, geparst und in zwei schnellen SQLite-Datenbanken mit FTS5-Volltextsuche gespeichert (`data/goae.db` und `data/goz.db`):

### GOÄ (`goae_*`)
1. **Amtliche GOÄ-XML des Bundes** (`gesetze-im-internet.de/go__1982/xml.zip`, BMJ/BfJ, amtliches Werk gemäß § 5 Abs. 1 UrhG):
   - **§§ 1–14 GOÄ** (inkl. §§ 5a, 5b, 6a) und alle **2.844 GOÄ-Ziffern** der Abschnitte **A–P** (inkl. Zuschlägen `A–J`, `K 1`, `K 2`, 505 Labor-*Katalog*-Leistungen, `H1`–`H4`-Kennzeichnungen und allen **51 *Allgemeinen Bestimmungen***)
   - Deterministische EUR-Berechnung (`Punktzahl × 0,0582873 €`, § 5 Abs. 1 GOÄ) inkl. Gebührenrahmen (`2,3×/3,5×`, `1,8×/2,5×`, `1,15×/1,3×`, `1,0×`-Zuschläge, PKV-*Basistarif* & *Standardtarif*)
2. **BÄK-*Verzeichnis der Analogen Bewertungen*** (`bundesaerztekammer.de`, § 6 Abs. 2 GOÄ):
   - Alle **73 offiziellen A-Ziffern** (`A 36` bis `A 7029`) inkl. mehrteiliger und gebrochener Analogbewertungen
3. **BÄK-*Aktuelle Abrechnungsempfehlungen* (2020–2026)** (`bundesaerztekammer.de`):
   - **20 aktuelle BÄK-Empfehlungen (PDF)** mit Volltextindexierung (u. a. Psychotherapie 2025, Telemonitoring 01/2026, Lungenkrebsscreening 04/2026, OCT, Telemedizin, Endoskopie, HNO)

### GOZ (`goz_*`)
1. **Amtliche GOZ-XML des Bundes** (`gesetze-im-internet.de/goz_1987/xml.zip`, BMJ/BfJ, amtliches Werk gemäß § 5 Abs. 1 UrhG):
   - **§§ 1–12 GOZ** (inkl. § 6 Abs. 1 Analogabrechnung, § 6 Abs. 2 geöffnete GOÄ-Abschnitte, § 7 stationäre Minderung, § 8 Entschädigungen, § 9 Zahntechnik, § 10 Rechnung) und alle **215 GOZ-Ziffern** der Abschnitte **A–L** (ohne I) inkl. **10 *Allgemeinen Bestimmungen***
   - Deterministische EUR-Berechnung (`Punktzahl × 0,0562421 €`, § 5 Abs. 1 GOZ) inkl. `1,0×/2,3×/3,5×`, `1,0×`-Zuschlägen (`0110`, `0120`, `0500–0530`), PKV-*Basistarif* (`2,0×`) & *Standardtarif* (`1,7×`)
2. **Offizielle BZÄK-Analogliste** (`bzaek.de`):
   - Alle **201 anerkannten selbstständigen zahnärztlichen Analogleistungen** gemäß § 6 Abs. 1 GOZ (Abschnitte A–K)
3. **Beratungsforum für Gebührenordnungsfragen** (`bzaek.de`):
   - Alle **66 gemeinsamen Beschlüsse** von BZÄK, PKV-Verband und Beihilfeträgern mit Volltextsuche und automatischer Ziffern-Verknüpfung

## Installation & Start (HTTP)

```bash
# 1. Abhängigkeiten installieren
uv sync

# 2. Offizielle GOÄ- und GOZ-Quellen herunterladen und Datenbanken erstellen
uv run goae-goz-ingest

# 3. HTTP-MCP-Server starten (Standard: http://127.0.0.1:8000/mcp)
uv run goae-goz-mcp
```

Weitere Startoptionen:

```bash
# Eigene Host/Port/Pfad-Konfiguration (Standard: zustandsloses Streamable HTTP)
uv run goae-goz-mcp --host 0.0.0.0 --port 8000 --path /mcp

# Optional mit Session-Tracking (stateful)
uv run goae-goz-mcp --stateful

# Direkt über uvicorn (ASGI-App)
uv run uvicorn goae_goz_mcp.server:app --host 0.0.0.0 --port 8000

# Optional weiterhin als lokaler stdio-Server nutzbar
uv run goae-goz-mcp --transport stdio

# Datenbanken offline aus zwischengespeicherten Rohdaten neu bauen
uv run goae-goz-ingest --offline
```

**HTTP-Endpunkte:**
* **MCP Streamable HTTP:** `http://127.0.0.1:8000/mcp`
* **Health-Check:** `GET http://127.0.0.1:8000/health`

## Betrieb mit Docker & Docker Compose

Der Host-Port (sowie Pfad und Stateless-Modus) wird über die `.env`-Datei konfiguriert:

```bash
# 1. Beispiel-Konfiguration kopieren und ggf. PORT anpassen
cp .env.example .env

# 2. Container bauen und starten
docker compose up -d --build
```

Beim ersten Start lädt der Container fehlende Datenbanken (`data/goae.db`, `data/goz.db`) automatisch über `goae-goz-ingest` herunter und speichert sie persistent im eingebundenen `./data`-Verzeichnis.

```bash
# Health-Check prüfen (Standard-Port 8000 oder dein konfigurierter PORT)
curl http://127.0.0.1:8000/health

# Amtliche Quellen & BÄK-/BZÄK-Daten im Container manuell aktualisieren
docker compose run --rm goae-goz-mcp goae-goz-ingest --force
```

## Konfiguration im MCP-Client (HTTP)

```json
{
  "mcpServers": {
    "goae-goz": {
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

## Verfügbare MCP-Tools & Ressourcen

### GOÄ-Tools (`goae_*`)

| Tool | Beschreibung |
|---|---|
| `goae_search` | Volltext- und Teilwortsuche über alle GOÄ-Ziffern (optional Abschnitt `A`–`P`), BÄK-Analogbewertungen und -Abrechnungsempfehlungen. |
| `goae_lookup_ziffer` | Detailabfrage einer GOÄ-Ziffer (`1`, `3`, `K 1`, `250a`, `3562.H1`) oder BÄK-A-Ziffer (`A 36`, `A 707`) inkl. EUR-Tabelle, Regeln und *Allgemeinen Bestimmungen*. |
| `goae_search_analog` | Suche in den BÄK-Analogbewertungen (`A`-Ziffern) und den aktuellen BÄK-Abrechnungsempfehlungen (2020–2026). |
| `goae_get_abrechnungsempfehlung` | Vollständiger geparster Text, referenzierte GOÄ-Ziffern und offizielle BÄK-PDF-URL einer Abrechnungsempfehlung. |
| `goae_calculate_fee` | Rechnungsrechner für GOÄ-/Analog-Positionen inkl. Faktorprüfung (§ 5 / Basistarif / Standardtarif), Begründungshinweis (§ 12 Abs. 3), optionaler § 6a-Minderung (`-25 %` / `-15 %`) und Kombinationsprüfung. |
| `goae_check_combinations` | Prüfung auf Ausschluss-, Kombinations- und Bündelungsbestimmungen in der GOÄ. |
| `goae_get_section_rules` | Struktur und amtliche *Allgemeine Bestimmungen* eines GOÄ-Abschnitts (`A`–`P`). |
| `goae_get_paragraph` | Amtlicher Wortlaut der §§ 1–14 GOÄ. |
| `goae_calculate_travel` | Berechnung von Wegegeld (§ 8 GOÄ, ≤ 25 km) und Reiseentschädigung (§ 9 GOÄ, > 25 km). |

### GOZ-Tools (`goz_*`)

| Tool | Beschreibung |
|---|---|
| `goz_search` | Volltext- und Teilwortsuche über alle GOZ-Ziffern (optional Abschnitt `A`–`L`), die BZÄK-Analogliste und Beratungsforum-Beschlüsse. |
| `goz_lookup_ziffer` | Detailabfrage einer GOZ-Ziffer (`0010`, `1040`, `2197`, `0110`, `9010`) inkl. EUR-Tabelle, Abrechnungsbestimmungen, *Allgemeinen Bestimmungen* und passenden Beratungsforum-Beschlüssen. |
| `goz_search_analog` | Suche in der BZÄK-Analogliste (§ 6 Abs. 1 GOZ, Abschnitte A–K) und den Beschlüssen des Beratungsforums. |
| `goz_get_beschluss` | Vollständiger Wortlaut und BZÄK-Link eines Beratungsforum-Beschlusses (per Slug oder Beschluss-Nummer). |
| `goz_calculate_fee` | Rechnungsrechner für GOZ-Positionen inkl. Faktorprüfung (§ 5 / Basistarif `2,0×` / Standardtarif `1,7×`), Begründungshinweis (§ 10 Abs. 3), optionaler § 7-Minderung (`-25 %` / `-15 %`) und Kombinations-/Beratungsforum-Prüfung. |
| `goz_check_combinations` | Prüfung auf GOZ-Ausschlussbestimmungen, Abschnittsregeln und einschlägige Beratungsforum-Beschlüsse. |
| `goz_get_section_rules` | Amtliche *Allgemeine Bestimmungen* eines GOZ-Abschnitts (`A`–`L`). |
| `goz_get_paragraph` | Amtlicher Wortlaut der §§ 1–12 GOZ. |
| `goz_calculate_travel` | Berechnung von Wegegeld (§ 8 Abs. 2 GOZ, ≤ 25 km) und Reiseentschädigung (§ 8 Abs. 3 GOZ, > 25 km). |

### MCP-Ressourcen
* `goae://metadata` · `goae://sections`
* `goz://metadata` · `goz://sections`

## Tests

```bash
uv run pytest
```

## Rechtlicher Hinweis

Die amtlichen Texte der GOÄ und GOZ (`gesetze-im-internet.de`) sind Rechtsverordnungen und als amtliche Werke gemäß § 5 Abs. 1 UrhG gemeinfrei. Die *Analogbewertungen*, *Abrechnungsempfehlungen*, die *BZÄK-Analogliste* sowie die *Beschlüsse des Beratungsforums* werden erst beim lokalen Einlesen direkt von `bundesaerztekammer.de` bzw. `bzaek.de` geladen und nicht mit diesem Repository weiterverbreitet. Dieses Projekt dient ausschließlich als technische Nachschlage- und Berechnungshilfe und stellt keine Rechts- oder Abrechnungsberatung dar.
