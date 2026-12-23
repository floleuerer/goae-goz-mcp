"""Legal constants, multiplier frames, and official source URLs for the German GOZ."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

# Official source URLs
GOZ_XML_ZIP_URL = "https://www.gesetze-im-internet.de/goz_1987/xml.zip"
BZAEK_BASE_URL = "https://www.bzaek.de"
BZAEK_ANALOG_URL = "https://www.bzaek.de/goz/goz-kommentar/analoge-leistungen.html"
BZAEK_BERATUNGSFORUM_URL = "https://www.bzaek.de/goz/beratungsforum-fuer-gebuehrenordnungsfragen.html"

# § 5 Abs. 1 Satz 3 GOZ: Punktwert = 5,62421 Cent = 0,0562421 EUR
PUNKTWERT_EUR = Decimal("0.0562421")


@dataclass(frozen=True)
class GozMultiplierFrame:
    """Fee multiplier limits for a GOZ rate frame."""

    name: str
    label_de: str
    legal_basis: str
    min_factor: Decimal
    threshold_factor: Decimal  # Regelhöchstsatz (2.3x)
    max_factor: Decimal  # Höchstsatz (3.5x)
    basis_max_factor: Decimal  # PKV Basistarif (§ 75 Abs. 3a SGB V: 2.0x)
    standard_max_factor: Decimal  # PKV Standardtarif (§ 5a GOZ / PKV-BZÄK: 1.7x)


RATE_FRAMES: dict[str, GozMultiplierFrame] = {
    "standard": GozMultiplierFrame(
        name="standard",
        label_de="Regulärer GOZ-Gebührenrahmen",
        legal_basis="§ 5 Abs. 1 & 2 GOZ",
        min_factor=Decimal("1.0"),
        threshold_factor=Decimal("2.3"),
        max_factor=Decimal("3.5"),
        basis_max_factor=Decimal("2.0"),
        standard_max_factor=Decimal("1.7"),
    ),
    "fixed_1_0": GozMultiplierFrame(
        name="fixed_1_0",
        label_de="Nur Einfachsatz (GOZ-Zuschläge)",
        legal_basis="Allgemeine Bestimmungen / Abrechnungsbestimmungen GOZ",
        min_factor=Decimal("1.0"),
        threshold_factor=Decimal("1.0"),
        max_factor=Decimal("1.0"),
        basis_max_factor=Decimal("1.0"),
        standard_max_factor=Decimal("1.0"),
    ),
}

# Zuschläge restricted to 1.0x (Einfachsatz): OP-Mikroskop (0110), Laser (0120), ambulante OP (0500–0530)
SINGLE_FACTOR_CODES: frozenset[str] = frozenset({"0110", "0120", "0500", "0510", "0520", "0530"})

# § 8 Abs. 2 GOZ Wegegeld tiers (official statutory EUR amounts since GOZ 2012)
WEGEGELD_TIERS_EUR: list[tuple[Decimal, Decimal, Decimal]] = [
    # (max_km, day_eur, night_eur)
    (Decimal("2"), Decimal("4.30"), Decimal("8.60")),
    (Decimal("5"), Decimal("8.00"), Decimal("12.30")),
    (Decimal("10"), Decimal("12.30"), Decimal("18.40")),
    (Decimal("25"), Decimal("18.40"), Decimal("30.70")),
]

# § 8 Abs. 3 GOZ Reiseentschädigung (> 25 km)
REISE_KM_EUR = Decimal("0.42")
REISE_ABSENCE_LE_8H_EUR = Decimal("56.00")
REISE_ABSENCE_GT_8H_EUR = Decimal("112.50")
