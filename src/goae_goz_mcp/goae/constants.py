"""Legal constants, multiplier frames, and official data source URLs for the German GOÄ."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

# Official source URLs
GOAE_XML_ZIP_URL = "https://www.gesetze-im-internet.de/go__1982/xml.zip"
BAEK_ANALOG_PDF_URL = (
    "https://www.bundesaerztekammer.de/fileadmin/user_upload/_old-files/"
    "downloads/pdf-Ordner/GOAE/Verzeichnis_der_Analogen_Bewertungen_2020.pdf"
)
BAEK_AKTUELL_URL = (
    "https://www.bundesaerztekammer.de/themen/aerzte/honorar/goae/"
    "abrechnungsempfehlungen-und-analogbewertungen/"
    "aktuelle-abrechnungsempfehlung-analogbewertungen"
)
BAEK_BASE_URL = "https://www.bundesaerztekammer.de"

# § 5 Abs. 1 Satz 3 GOÄ: Punktwert = 5,82873 Cent = 0,0582873 EUR
PUNKTWERT_EUR = Decimal("0.0582873")

# DM -> EUR official conversion rate (used for §§ 8, 9 statutory DM amounts)
DM_PER_EUR = Decimal("1.95583")


@dataclass(frozen=True)
class MultiplierFrame:
    """Fee multiplier limits for a GOÄ rate frame."""

    name: str
    label_de: str
    legal_basis: str
    min_factor: Decimal
    threshold_factor: Decimal  # Regelhöchstsatz / Schwellenwert (above requires Begründung)
    max_factor: Decimal  # Höchstsatz
    basis_max_factor: Decimal  # PKV Basistarif (§ 75 Abs. 3a SGB V / BÄK-PKV)
    standard_max_factor: Decimal  # PKV Standardtarif (BÄK-PKV / § 5b)
    standard_statutory_factor: Decimal  # Statutory § 5b GOÄ


RATE_FRAMES: dict[str, MultiplierFrame] = {
    "standard": MultiplierFrame(
        name="standard",
        label_de="Regulärer Gebührenrahmen (persönliche ärztliche Leistungen)",
        legal_basis="§ 5 Abs. 1 & 2 GOÄ",
        min_factor=Decimal("1.0"),
        threshold_factor=Decimal("2.3"),
        max_factor=Decimal("3.5"),
        basis_max_factor=Decimal("1.2"),
        standard_max_factor=Decimal("1.8"),
        standard_statutory_factor=Decimal("1.7"),
    ),
    "reduced": MultiplierFrame(
        name="reduced",
        label_de="Reduzierter Gebührenrahmen (Abschnitte A, E, O)",
        legal_basis="§ 5 Abs. 3 GOÄ",
        min_factor=Decimal("1.0"),
        threshold_factor=Decimal("1.8"),
        max_factor=Decimal("2.5"),
        basis_max_factor=Decimal("1.0"),
        standard_max_factor=Decimal("1.38"),
        standard_statutory_factor=Decimal("1.3"),
    ),
    "lab": MultiplierFrame(
        name="lab",
        label_de="Labor-Gebührenrahmen (Abschnitt M und Nr. 437)",
        legal_basis="§ 5 Abs. 4 GOÄ",
        min_factor=Decimal("1.0"),
        threshold_factor=Decimal("1.15"),
        max_factor=Decimal("1.3"),
        basis_max_factor=Decimal("0.9"),
        standard_max_factor=Decimal("1.16"),
        standard_statutory_factor=Decimal("1.1"),
    ),
    "fixed_1_0": MultiplierFrame(
        name="fixed_1_0",
        label_de="Nur Einfachsatz (Zuschläge / Ergänzungsleistungen)",
        legal_basis="Allgemeine Bestimmungen / Leistungslegende GOÄ",
        min_factor=Decimal("1.0"),
        threshold_factor=Decimal("1.0"),
        max_factor=Decimal("1.0"),
        basis_max_factor=Decimal("1.0"),
        standard_max_factor=Decimal("1.0"),
        standard_statutory_factor=Decimal("1.0"),
    ),
}


def _expand_ranges(*items: int | tuple[int, int] | str) -> frozenset[str]:
    codes: set[str] = set()
    for item in items:
        if isinstance(item, str):
            codes.add(item)
        elif isinstance(item, int):
            codes.add(str(item))
        else:
            start, end = item
            for n in range(start, end + 1):
                codes.add(str(n))
    return frozenset(codes)


# Exact list from Anlage Abschnitt A ("Gebühren in besonderen Fällen") -> § 5 Abs. 3 (1.8x / 2.5x)
SECTION_A_REDUCED_CODES: frozenset[str] = _expand_ranges(
    # Abschnitt B
    2,
    56,
    # Abschnitt C
    250,
    "250a",
    402,
    403,
    # Abschnitt F
    602,
    (605, 617),
    (620, 624),
    (635, 647),
    650,
    651,
    653,
    654,
    (657, 661),
    (665, 666),
    725,
    726,
    (759, 761),
    # Abschnitt G
    (855, 857),
    # Abschnitt H
    1001,
    1002,
    # Abschnitt I
    (1255, 1257),
    1259,
    1260,
    1262,
    1263,
    (1268, 1270),
    # Abschnitt J
    1401,
    (1403, 1406),
    (1558, 1560),
    # Abschnitt N
    (4850, 4873),
)

# § 5 Abs. 4: Section M + Nr. 437
LAB_EXTRA_CODES: frozenset[str] = frozenset({"437"})

# Codes restricted to 1.0x (Einfachsatz) by Allgemeine Bestimmungen in their section
SINGLE_FACTOR_SECTION_CODES: frozenset[str] = frozenset(
    {
        # Abschnitt B II: Zuschläge A–D, K 1
        "A",
        "B",
        "C",
        "D",
        "K 1",
        # Abschnitt B V: Zuschläge E–J, K 2
        "E",
        "F",
        "G",
        "H",
        "K 2",
        # Note: Zuschlag J is also 1.0x in B V (and exempt from § 6a reduction)
        "J",
        # Abschnitt C VI: Sonographie-Zuschläge 401, 404, 406
        "401",
        "404",
        "406",
        # Abschnitt C VIII: Ambulante OP- & Anästhesie-Zuschläge 440–449
        "440",
        "441",
        "442",
        "443",
        "444",
        "445",
        "446",
        "447",
        "448",
        "449",
        # Abschnitt O I: 5298 (Röntgen-Zuschlag), 5377, 5378 (CT-Zuschläge)
        "5298",
        "5377",
        "5378",
        # Abschnitt O II: 5480–5485 (Nuklearmedizin-Ergänzungsleistungen)
        "5480",
        "5481",
        "5482",
        "5483",
        "5484",
        "5485",
        # Abschnitt O III: 5731–5733 (MRT-Zuschläge)
        "5731",
        "5732",
        "5733",
        # Abschnitt O IV: 5841 (Brachytherapie-Zuschlag)
        "5841",
    }
)

# § 8 GOÄ Wegegeld tiers (DM amounts from statute converted at 1.95583 DM/EUR)
WEGEGELD_TIERS: list[tuple[Decimal, Decimal, Decimal]] = [
    # (max_km, day_dm, night_dm)
    (Decimal("2"), Decimal("7"), Decimal("14")),
    (Decimal("5"), Decimal("13"), Decimal("20")),
    (Decimal("10"), Decimal("20"), Decimal("30")),
    (Decimal("25"), Decimal("30"), Decimal("50")),
]

# § 9 GOÄ Reiseentschädigung (> 25 km)
REISE_KM_DM = Decimal("0.50")  # 50 Pfennig per driven km (~0.26 EUR/km)
REISE_ABSENCE_LE_8H_DM = Decimal("100")  # 51.13 EUR
REISE_ABSENCE_GT_8H_DM = Decimal("200")  # 102.26 EUR
