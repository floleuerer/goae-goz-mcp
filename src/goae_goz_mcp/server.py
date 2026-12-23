"""Official MCP v2 server for German GOÄ and GOZ with prefixed tools (`goae_*`, `goz_*`)."""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from .config import Settings, settings as default_settings
from .goae.constants import RATE_FRAMES as GOAE_RATE_FRAMES
from .goae.db import GoaeDatabase
from .goae.pricing import (
    apply_inpatient_reduction as goae_apply_inpatient_reduction,
    calculate_travel_compensation as goae_calculate_travel_compensation,
    compute_fee_eur as goae_compute_fee_eur,
    round_eur as goae_round_eur,
    validate_factor as goae_validate_factor,
)
from .goz.constants import RATE_FRAMES as GOZ_RATE_FRAMES
from .goz.db import GozDatabase
from .goz.pricing import (
    apply_inpatient_reduction as goz_apply_inpatient_reduction,
    calculate_travel_compensation as goz_calculate_travel_compensation,
    compute_fee_eur as goz_compute_fee_eur,
    round_eur as goz_round_eur,
    validate_factor as goz_validate_factor,
)

logger = logging.getLogger(__name__)

READ_ONLY_ANNOTATIONS = ToolAnnotations(read_only_hint=True)

SERVER_DESCRIPTION = (
    "Official German medical (GOÄ) and dental (GOZ) fee schedules including BÄK/BZÄK "
    "Analogbewertungen, Abrechnungsempfehlungen, Beratungsforum resolutions, deterministic "
    "EUR fee calculation, and billing combination checks."
)

SERVER_INSTRUCTIONS = """\
You are connected to the unified German medical & dental fee schedule MCP server (GOÄ + GOZ).
Tools are separated by prefix:
- `goae_*`: Gebührenordnung für Ärzte (GOÄ 1982/1996, Punktwert 0,0582873 €), BÄK Analogbewertungen (A-Ziffern, § 6 Abs. 2 GOÄ), and BÄK Aktuelle Abrechnungsempfehlungen (2020–2026).
- `goz_*`: Gebührenordnung für Zahnärzte (GOZ 1987/2012, Punktwert 0,0562421 €), BZÄK Analogliste (§ 6 Abs. 1 GOZ), and Beratungsforum für Gebührenordnungsfragen resolutions (BZÄK/PKV/Beihilfe).

Important domain rules:
- Never mix GOÄ and GOZ point values or multiplier frames: GOÄ has standard (2.3x/3.5x), reduced (1.8x/2.5x), lab (1.15x/1.3x), and 1.0x Zuschläge; GOZ has standard (2.3x/3.5x) and 1.0x Zuschläge (0110, 0120, 0500–0530).
- Dentists frequently bill opened GOÄ sections on the same invoice under § 6 Abs. 2 GOZ (e.g. GOÄ 1, 5, 5000) — use `goz_*` for GOZ codes and `goae_*` for those GOÄ codes.
- Always use lookup / calculation / combination tools rather than recalling fees or exclusions from memory.
"""


class GoaeInvoiceItemInput(BaseModel):
    """One GOÄ or BÄK Analogbewertung line item."""

    number: str = Field(
        description="GOÄ Ziffer (e.g. '1', '3', 'K 1', '250a', '3562') or BÄK Analog code (e.g. 'A 36', 'A 707')."
    )
    factor: float | None = Field(
        default=None,
        description="Steigerungsfaktor (defaults to Regelhöchstsatz / Basistarif / Standardtarif cap if omitted).",
    )
    count: int = Field(default=1, ge=1, description="Anzahl.")


class GozInvoiceItemInput(BaseModel):
    """One GOZ line item."""

    number: str = Field(description="4-digit GOZ Ziffer (e.g. '0010', '1040', '2197', '9010', '0110').")
    factor: float | None = Field(
        default=None,
        description="Steigerungsfaktor (defaults to 2.3x normal, 2.0x basis, 1.7x standard, 1.0x for Zuschläge).",
    )
    count: int = Field(default=1, ge=1, description="Anzahl (e.g. teeth / sessions).")


def create_server(
    goae_db: GoaeDatabase | None = None,
    goz_db: GozDatabase | None = None,
    cfg: Settings | None = None,
) -> MCPServer:
    """Create and configure the unified GOÄ + GOZ MCPServer."""
    cfg = cfg or default_settings
    goae_holder: list[GoaeDatabase | None] = [goae_db]
    goz_holder: list[GozDatabase | None] = [goz_db]

    def get_goae_db() -> GoaeDatabase:
        if goae_holder[0] is None:
            goae_holder[0] = GoaeDatabase(cfg.resolved_goae_db_path())
        return goae_holder[0]

    def get_goz_db() -> GozDatabase:
        if goz_holder[0] is None:
            goz_holder[0] = GozDatabase(cfg.resolved_goz_db_path())
        return goz_holder[0]

    mcp = MCPServer(
        "goae-goz-mcp",
        title="GOÄ & GOZ MCP",
        description=SERVER_DESCRIPTION,
        instructions=SERVER_INSTRUCTIONS,
        debug=cfg.debug,
    )

    # -----------------------------------------------------------------------
    # HTTP Health endpoint
    # -----------------------------------------------------------------------

    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(_request: Request) -> JSONResponse:
        """Health check endpoint returning database readiness and catalog counts."""
        status: dict[str, Any] = {
            "status": "ok",
            "server": "goae-goz-mcp",
            "ready": True,
            "catalogs": {},
        }
        http_code = 200
        for name, getter in (("goae", get_goae_db), ("goz", get_goz_db)):
            try:
                meta = getter().get_metadata()
                status["catalogs"][name] = {
                    "ready": True,
                    "catalog_version": meta.get("catalog_version"),
                    "stand": meta.get("stand"),
                    "ziffern_count": int(meta.get("ziffern_count", 0)),
                    "analog_count": int(meta.get("analog_count", 0)),
                }
            except Exception as exc:
                status["status"] = "degraded"
                status["ready"] = False
                status["catalogs"][name] = {"ready": False, "error": str(exc)}
                http_code = 503
        return JSONResponse(status, status_code=http_code)

    # -----------------------------------------------------------------------
    # MCP Resources (GOÄ + GOZ)
    # -----------------------------------------------------------------------

    @mcp.resource("goae://metadata")
    def resource_goae_metadata() -> str:
        """GOÄ catalog version, legal Stand, source URLs, and record counts."""
        return json.dumps(get_goae_db().get_metadata(), ensure_ascii=False, indent=2)

    @mcp.resource("goae://sections")
    def resource_goae_sections() -> str:
        """Complete A–P section and subsection index of the GOÄ Gebührenverzeichnis."""
        return json.dumps(get_goae_db().list_sections(), ensure_ascii=False, indent=2)

    @mcp.resource("goz://metadata")
    def resource_goz_metadata() -> str:
        """GOZ catalog version, legal Stand, source URLs, and record counts."""
        return json.dumps(get_goz_db().get_metadata(), ensure_ascii=False, indent=2)

    @mcp.resource("goz://sections")
    def resource_goz_sections() -> str:
        """Complete A–L section index of the GOZ Gebührenverzeichnis (GOZ omits I)."""
        return json.dumps(get_goz_db().list_sections(), ensure_ascii=False, indent=2)

    # -----------------------------------------------------------------------
    # GOÄ Tools (`goae_*`)
    # -----------------------------------------------------------------------

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_search(
        query: Annotated[
            str,
            Field(description="German search term(s) or GOÄ code (e.g. 'Beratung', 'Sonographie', 'EKG', 'OCT', '3')."),
        ],
        section: Annotated[
            str | None,
            Field(description="Optional GOÄ section letter A–P (e.g. 'B', 'C', 'M', 'O')."),
        ] = None,
        include_analog: Annotated[
            bool,
            Field(description="Also search BÄK Analogbewertungen (A-codes) and recent Abrechnungsempfehlungen (default True)."),
        ] = True,
        limit: Annotated[int, Field(ge=1, le=50, description="Max official GOÄ Ziffern to return (1–50).")] = 15,
    ) -> dict[str, Any]:
        """[GOÄ] Search official GOÄ Ziffern, BÄK Analogbewertungen (A-codes), and recent BÄK Abrechnungsempfehlungen."""
        db = get_goae_db()
        res = db.search_goae(query=query, section=section, include_analog=include_analog, limit=limit)
        meta = db.get_metadata()
        res["catalog_version"] = meta.get("catalog_version", "goae-1982")
        res["stand"] = meta.get("stand", "")
        return res

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_lookup_ziffer(
        number: Annotated[
            str,
            Field(
                description="GOÄ Ziffer (e.g. '1', '3', 'A', 'K 1', '250a', '3562', '3562.H1') or BÄK Analog code (e.g. 'A 36', 'A 707')."
            ),
        ],
    ) -> dict[str, Any]:
        """[GOÄ] Look up a specific GOÄ Ziffer or BÄK Analogbewertung with EUR fee table, billing rules, and section Allgemeine Bestimmungen."""
        db = get_goae_db()
        res = db.lookup_code(number, include_context=True)
        if res is None:
            return {
                "error": f"GOÄ code '{number}' not found.",
                "hint": "Use `goae_search` or `goae_search_analog` to search by keyword.",
            }
        meta = db.get_metadata()
        res["catalog_version"] = meta.get("catalog_version", "goae-1982")
        res["stand"] = meta.get("stand", "")
        return res

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_search_analog(
        query: Annotated[
            str,
            Field(
                description="Search keyword or A-code (e.g. 'OCT', 'Kapselendoskopie', 'Telemedizin', 'Psychotherapie', 'Troponin', 'A 707')."
            ),
        ] = "",
        category: Annotated[
            str | None,
            Field(description="Optional category filter for Abrechnungsempfehlungen (e.g. 'Psychotherapie', 'Augenheilkunde', 'Telemedizin')."),
        ] = None,
        include_empfehlungen: Annotated[
            bool,
            Field(description="Include 2020–2026 BÄK Aktuelle Abrechnungsempfehlungen PDFs (default True)."),
        ] = True,
        limit: Annotated[int, Field(ge=1, le=50, description="Max results per list (1–50).")] = 15,
    ) -> dict[str, Any]:
        """[GOÄ] Search official BÄK Analogbewertungen (§ 6 Abs. 2 GOÄ, A-Ziffern) and 2020–2026 BÄK Abrechnungsempfehlungen."""
        return get_goae_db().search_analog(
            query=query,
            category=category,
            include_empfehlungen=include_empfehlungen,
            limit=limit,
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_get_abrechnungsempfehlung(
        slug: Annotated[str, Field(description="Slug returned by `goae_search_analog` or `goae_search`.")],
    ) -> dict[str, Any]:
        """[GOÄ] Retrieve full parsed text, referenced GOÄ codes, and official BÄK PDF URL for a BÄK Abrechnungsempfehlung."""
        res = get_goae_db().get_empfehlung(slug)
        if res is None:
            return {
                "error": f"Abrechnungsempfehlung '{slug}' not found.",
                "hint": "Call `goae_search_analog(query='')` to list available slugs.",
            }
        return res

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_calculate_fee(
        items: Annotated[list[GoaeInvoiceItemInput], Field(description="List of GOÄ Ziffern or BÄK A-codes to calculate.")],
        tariff: Annotated[
            Literal["normal", "basis", "standard"],
            Field(description="Tariff rules: 'normal' (§ 5 GOÄ), 'basis' (PKV Basistarif), or 'standard' (PKV Standardtarif)."),
        ] = "normal",
        inpatient_mode: Annotated[
            Literal["outpatient", "hospital", "belegarzt"] | None,
            Field(description="Optional § 6a GOÄ inpatient reduction: 'hospital' (-25%), 'belegarzt' (-15%), or None/'outpatient'. Zuschlag J is exempt."),
        ] = None,
    ) -> dict[str, Any]:
        """[GOÄ] Calculate EUR totals for GOÄ / BÄK Analog items, validate factors (§ 5), apply optional § 6a reduction, and check combinations."""
        db = get_goae_db()
        lines: list[dict[str, Any]] = []
        errors: list[str] = []
        subtotal_before_6a = Decimal("0.00")
        total_6a_reduction = Decimal("0.00")
        grand_total = Decimal("0.00")
        any_justification_needed = False

        def default_factor_for(rate_frame: str) -> Decimal:
            frame = GOAE_RATE_FRAMES.get(rate_frame, GOAE_RATE_FRAMES["standard"])
            if tariff == "basis":
                return frame.basis_max_factor
            if tariff == "standard":
                return frame.standard_max_factor
            return frame.threshold_factor

        for item in items:
            rec = db.lookup_code(item.number, include_context=False)
            if rec is None:
                errors.append(f"GOÄ code '{item.number}' not found.")
                continue

            if rec["type"] == "goae_ziffer":
                code_id = rec["number"]
                pricing = rec["pricing"]
                pts = pricing.get("points")
                rate_frame = pricing["rate_frame"]
                factor = Decimal(str(item.factor)) if item.factor is not None else default_factor_for(rate_frame)
                validation = goae_validate_factor(rate_frame, factor, tariff=tariff)
                if validation["requires_justification"]:
                    any_justification_needed = True

                if pts is None:
                    lines.append(
                        {
                            "number": code_id,
                            "type": "goae_ziffer",
                            "description": rec["description"],
                            "count": item.count,
                            "factor": float(factor),
                            "rate_frame": rate_frame,
                            "line_total_eur": None,
                            "validation": validation,
                            "note": "Variable / percentage-based Zuschlag — see billing_notes.",
                            "billing_notes": rec.get("billing_notes", []),
                        }
                    )
                    continue

                unit_eur = goae_compute_fee_eur(pts, factor)
                line_before_6a = goae_round_eur(unit_eur * Decimal(item.count))
                line_after_6a, reduction = goae_apply_inpatient_reduction(line_before_6a, code_id, inpatient_mode)
                subtotal_before_6a += line_before_6a
                total_6a_reduction += reduction
                grand_total += line_after_6a

                lines.append(
                    {
                        "number": code_id,
                        "type": "goae_ziffer",
                        "description": rec["description"],
                        "points": pts,
                        "rate_frame": rate_frame,
                        "factor": float(factor),
                        "count": item.count,
                        "unit_fee_eur": float(unit_eur),
                        "subtotal_eur": float(line_before_6a),
                        "inpatient_reduction_eur": float(reduction),
                        "line_total_eur": float(line_after_6a),
                        "validation": validation,
                    }
                )
            else:
                code_id = rec["code"]
                rate_frame = rec["pricing"]["rate_frame"]
                factor = Decimal(str(item.factor)) if item.factor is not None else default_factor_for(rate_frame)
                validation = goae_validate_factor(rate_frame, factor, tariff=tariff)
                if validation["requires_justification"]:
                    any_justification_needed = True

                refs = rec.get("analog_refs", [])
                refs_for_sum = refs[:1] if code_id == "A 7015" else refs
                unit_eur = Decimal("0.00")
                comp_breakdown: list[dict[str, Any]] = []
                for r in refs_for_sum:
                    pts = r.get("points")
                    if pts is None:
                        continue
                    mult = Decimal(str(r.get("multiplier", 1.0)))
                    eff_factor = Decimal("1.0") if r.get("single_factor_only") else factor
                    comp_eur = goae_round_eur(goae_compute_fee_eur(pts, eff_factor) * mult)
                    unit_eur += comp_eur
                    comp_breakdown.append(
                        {
                            "analog_ziffer": r["ziffer"],
                            "multiplier": float(mult),
                            "points": pts,
                            "applied_factor": float(eff_factor),
                            "single_factor_only": bool(r.get("single_factor_only")),
                            "component_eur": float(comp_eur),
                        }
                    )
                unit_eur = goae_round_eur(unit_eur)
                line_before_6a = goae_round_eur(unit_eur * Decimal(item.count))
                line_after_6a, reduction = goae_apply_inpatient_reduction(line_before_6a, code_id, inpatient_mode)
                subtotal_before_6a += line_before_6a
                total_6a_reduction += reduction
                grand_total += line_after_6a

                lines.append(
                    {
                        "number": code_id,
                        "type": "analog_bewertung",
                        "description": rec["description"],
                        "components": comp_breakdown,
                        "rate_frame": rate_frame,
                        "factor": float(factor),
                        "count": item.count,
                        "unit_fee_eur": float(unit_eur),
                        "subtotal_eur": float(line_before_6a),
                        "inpatient_reduction_eur": float(reduction),
                        "line_total_eur": float(line_after_6a),
                        "validation": validation,
                    }
                )

        combo_check = db.check_combinations([i.number for i in items])

        return {
            "catalog": "GOÄ",
            "tariff": tariff,
            "inpatient_mode": inpatient_mode or "outpatient",
            "items": lines,
            "errors": errors,
            "subtotal_before_6a_eur": float(goae_round_eur(subtotal_before_6a)),
            "inpatient_reduction_6a_eur": float(goae_round_eur(total_6a_reduction)),
            "grand_total_eur": float(goae_round_eur(grand_total)),
            "requires_written_justification": any_justification_needed,
            "combination_check": {
                "potential_conflicts": combo_check["potential_conflicts"],
                "general_restrictions": combo_check["general_restrictions"],
                "relevant_section_rules": combo_check["relevant_section_rules"],
            },
        }

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_check_combinations(
        numbers: Annotated[list[str], Field(description="List of GOÄ Ziffern / BÄK A-codes (e.g. ['1', '3', '7'] or ['A', 'B']).")],
    ) -> dict[str, Any]:
        """[GOÄ] Check official GOÄ exclusion, combination, and section-level bundling rules across a list of codes."""
        return get_goae_db().check_combinations(numbers)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_get_section_rules(
        section: Annotated[str, Field(description="GOÄ section letter A–P, or '' to list all sections.")] = "",
        subsection: Annotated[str | None, Field(description="Optional Roman numeral subsection (e.g. 'I', 'II', 'VI').")] = None,
    ) -> dict[str, Any]:
        """[GOÄ] Retrieve structure and official Allgemeine Bestimmungen for a GOÄ section A–P."""
        db = get_goae_db()
        if not section.strip():
            return {"sections": db.list_sections()}
        return db.get_section_rules(section, subsection)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_get_paragraph(
        paragraph: Annotated[str | None, Field(description="GOÄ paragraph (e.g. '5', '§ 6', '6a', '12'). Omit to list §§ 1–14.")] = None,
    ) -> dict[str, Any]:
        """[GOÄ] Read official legal text of §§ 1–14 GOÄ."""
        return get_goae_db().get_paragraph(paragraph)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goae"]})
    def goae_calculate_travel(
        distance_km: Annotated[float, Field(ge=0, description="One-way radius / distance in km.")],
        night: Annotated[bool, Field(description="Night visit (20:00–08:00) for § 8 Wegegeld.")] = False,
        multiple_patients: Annotated[int, Field(ge=1, description="Patients visited in same household/care home (§ 8 Abs. 3).")] = 1,
        transport_type: Annotated[Literal["car", "other"], Field(description="For > 25 km (§ 9): 'car' or 'other'.")] = "car",
        actual_transport_cost_eur: Annotated[float | None, Field(ge=0, description="Actual cost for transport_type='other'.")] = None,
        travel_hours: Annotated[float | None, Field(ge=0, description="Absence hours for § 9 daily allowance.")] = None,
        overnight_cost_eur: Annotated[float | None, Field(ge=0, description="Overnight accommodation cost (§ 9 Abs. 2 Nr. 3).")] = None,
    ) -> dict[str, Any]:
        """[GOÄ] Calculate § 8 GOÄ Wegegeld (<= 25 km) or § 9 GOÄ Reiseentschädigung (> 25 km)."""
        return goae_calculate_travel_compensation(
            distance_km=distance_km,
            night=night,
            multiple_patients=multiple_patients,
            transport_type=transport_type,
            actual_transport_cost_eur=actual_transport_cost_eur,
            travel_hours=travel_hours,
            overnight_cost_eur=overnight_cost_eur,
        )

    # -----------------------------------------------------------------------
    # GOZ Tools (`goz_*`)
    # -----------------------------------------------------------------------

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_search(
        query: Annotated[
            str,
            Field(description="German search term(s) or 4-digit GOZ code (e.g. 'Zahnreinigung', 'Implantat', '2197', 'Hypnose')."),
        ],
        section: Annotated[str | None, Field(description="Optional GOZ section letter A–H, J, K, or L.")] = None,
        include_analog: Annotated[
            bool,
            Field(description="Also search the BZÄK Analogliste (§ 6 Abs. 1 GOZ) and Beratungsforum resolutions (default True)."),
        ] = True,
        limit: Annotated[int, Field(ge=1, le=50, description="Max official GOZ Ziffern to return (1–50).")] = 15,
    ) -> dict[str, Any]:
        """[GOZ] Search official GOZ Ziffern, the BZÄK Analogliste (§ 6 Abs. 1 GOZ), and Beratungsforum resolutions."""
        db = get_goz_db()
        res = db.search_goz(query=query, section=section, include_analog=include_analog, limit=limit)
        meta = db.get_metadata()
        res["catalog_version"] = meta.get("catalog_version", "goz-2012")
        res["stand"] = meta.get("stand", "")
        return res

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_lookup_ziffer(
        number: Annotated[str, Field(description="4-digit GOZ Ziffer (e.g. '0010', '1040', '2197', '0110', '9010').")],
    ) -> dict[str, Any]:
        """[GOZ] Look up a specific GOZ Ziffer with EUR fee schedule, billing notes, section Allgemeine Bestimmungen, and Beratungsforum resolutions."""
        db = get_goz_db()
        res = db.lookup_ziffer(number, include_context=True)
        if res is None:
            return {
                "error": f"GOZ Ziffer '{number}' not found.",
                "hint": "Use `goz_search` or `goz_search_analog` to search by keyword.",
            }
        meta = db.get_metadata()
        res["catalog_version"] = meta.get("catalog_version", "goz-2012")
        res["stand"] = meta.get("stand", "")
        return res

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_search_analog(
        query: Annotated[
            str,
            Field(description="Search keyword or GOZ code (e.g. 'Hypnose', 'Aligner', 'Laser', 'Kariesrisikotest', '2197')."),
        ] = "",
        section: Annotated[str | None, Field(description="Optional section letter A–H, J, or K for BZÄK Analogliste.")] = None,
        include_beschluesse: Annotated[bool, Field(description="Include Beratungsforum resolutions (default True).")] = True,
        limit: Annotated[int, Field(ge=1, le=50, description="Max results per list (1–50).")] = 15,
    ) -> dict[str, Any]:
        """[GOZ] Search the official BZÄK Analogliste (§ 6 Abs. 1 GOZ) and Beratungsforum für Gebührenordnungsfragen resolutions."""
        return get_goz_db().search_analog(
            query=query,
            section=section,
            include_beschluesse=include_beschluesse,
            limit=limit,
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_get_beschluss(
        slug_or_nr: Annotated[str, Field(description="Slug (e.g. 'zuschlag-op-mikroskop') or Beschluss number (e.g. '01', '02').")],
    ) -> dict[str, Any]:
        """[GOZ] Retrieve the complete verbatim text and official BZÄK URL of a Beratungsforum resolution."""
        res = get_goz_db().get_beschluss(slug_or_nr)
        if res is None:
            return {
                "error": f"Beratungsforum Beschluss '{slug_or_nr}' not found.",
                "hint": "Call `goz_search_analog(query='')` to list available resolutions.",
            }
        return res

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_calculate_fee(
        items: Annotated[list[GozInvoiceItemInput], Field(description="List of GOZ Ziffern to calculate and validate.")],
        tariff: Annotated[
            Literal["normal", "basis", "standard"],
            Field(description="Tariff rules: 'normal' (§ 5 GOZ: 2.3x/3.5x), 'basis' (PKV Basistarif: 2.0x), or 'standard' (1.7x)."),
        ] = "normal",
        inpatient_mode: Annotated[
            Literal["outpatient", "hospital", "belegzahnarzt"] | None,
            Field(description="Optional § 7 GOZ inpatient reduction: 'hospital' (-25%), 'belegzahnarzt' (-15%), or None/'outpatient'."),
        ] = None,
    ) -> dict[str, Any]:
        """[GOZ] Calculate EUR totals for GOZ line items, validate factors (§ 5), apply optional § 7 reduction, and check combinations + Beratungsforum."""
        db = get_goz_db()
        lines: list[dict[str, Any]] = []
        errors: list[str] = []
        subtotal_before_7 = Decimal("0.00")
        total_7_reduction = Decimal("0.00")
        grand_total = Decimal("0.00")
        any_justification_needed = False

        def default_factor_for(rate_frame: str) -> Decimal:
            frame = GOZ_RATE_FRAMES.get(rate_frame, GOZ_RATE_FRAMES["standard"])
            if tariff == "basis":
                return frame.basis_max_factor
            if tariff == "standard":
                return frame.standard_max_factor
            return frame.threshold_factor

        for item in items:
            rec = db.lookup_ziffer(item.number, include_context=False)
            if rec is None:
                errors.append(f"GOZ Ziffer '{item.number}' not found.")
                continue

            code_id = rec["number"]
            pricing = rec["pricing"]
            pts = pricing.get("points")
            rate_frame = pricing["rate_frame"]
            factor = Decimal(str(item.factor)) if item.factor is not None else default_factor_for(rate_frame)
            validation = goz_validate_factor(rate_frame, factor, tariff=tariff)
            if validation["requires_justification"]:
                any_justification_needed = True

            if pts is None:
                lines.append(
                    {
                        "number": code_id,
                        "description": rec["description"],
                        "count": item.count,
                        "factor": float(factor),
                        "rate_frame": rate_frame,
                        "line_total_eur": None,
                        "validation": validation,
                        "note": "Variable / percentage-based Zuschlag (0120) or Teilleistung (2230/2240/5050/5060/5240) — see description & billing_notes.",
                        "billing_notes": rec.get("billing_notes", []),
                    }
                )
                continue

            unit_eur = goz_compute_fee_eur(pts, factor)
            line_before_7 = goz_round_eur(unit_eur * Decimal(item.count))
            line_after_7, reduction = goz_apply_inpatient_reduction(line_before_7, inpatient_mode)
            subtotal_before_7 += line_before_7
            total_7_reduction += reduction
            grand_total += line_after_7

            lines.append(
                {
                    "number": code_id,
                    "description": rec["description"],
                    "points": pts,
                    "rate_frame": rate_frame,
                    "factor": float(factor),
                    "count": item.count,
                    "unit_fee_eur": float(unit_eur),
                    "subtotal_eur": float(line_before_7),
                    "inpatient_reduction_eur": float(reduction),
                    "line_total_eur": float(line_after_7),
                    "validation": validation,
                }
            )

        combo_check = db.check_combinations([i.number for i in items])

        return {
            "catalog": "GOZ",
            "tariff": tariff,
            "inpatient_mode": inpatient_mode or "outpatient",
            "items": lines,
            "errors": errors,
            "subtotal_before_7_eur": float(goz_round_eur(subtotal_before_7)),
            "inpatient_reduction_7_eur": float(goz_round_eur(total_7_reduction)),
            "grand_total_eur": float(goz_round_eur(grand_total)),
            "requires_written_justification": any_justification_needed,
            "combination_check": {
                "potential_conflicts": combo_check["potential_conflicts"],
                "general_restrictions": combo_check["general_restrictions"],
                "relevant_section_rules": combo_check["relevant_section_rules"],
                "relevant_beratungsforum_beschluesse": combo_check["relevant_beratungsforum_beschluesse"],
            },
        }

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_check_combinations(
        numbers: Annotated[list[str], Field(description="List of GOZ Ziffern (e.g. ['2000', '2197'] or ['0500', '0510']).")],
    ) -> dict[str, Any]:
        """[GOZ] Check official GOZ exclusions, section rules, and Beratungsforum resolutions across a list of GOZ Ziffern."""
        return get_goz_db().check_combinations(numbers)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_get_section_rules(
        section: Annotated[str, Field(description="GOZ section letter A–H, J, K, or L, or '' to list all sections.")] = "",
    ) -> dict[str, Any]:
        """[GOZ] Retrieve official Allgemeine Bestimmungen for a GOZ section A–L or list all sections."""
        db = get_goz_db()
        if not section.strip():
            return {"sections": db.list_sections()}
        return db.get_section_rules(section)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_get_paragraph(
        paragraph: Annotated[str | None, Field(description="GOZ paragraph (e.g. '5', '§ 6', '9', '10'). Omit to list §§ 1–12.")] = None,
    ) -> dict[str, Any]:
        """[GOZ] Read official legal text of §§ 1–12 GOZ."""
        return get_goz_db().get_paragraph(paragraph)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, meta={"tags": ["goz"]})
    def goz_calculate_travel(
        distance_km: Annotated[float, Field(ge=0, description="One-way radius / distance in km.")],
        night: Annotated[bool, Field(description="Night visit (20:00–08:00) for § 8 Abs. 2 Wegegeld.")] = False,
        multiple_patients: Annotated[int, Field(ge=1, description="Patients visited in same household/care home (§ 8 Abs. 2 Satz 4).")] = 1,
        transport_type: Annotated[Literal["car", "other"], Field(description="For > 25 km (§ 8 Abs. 3): 'car' (0.42 EUR/km) or 'other'.")] = "car",
        actual_transport_cost_eur: Annotated[float | None, Field(ge=0, description="Actual cost for transport_type='other'.")] = None,
        travel_hours: Annotated[float | None, Field(ge=0, description="Absence hours for § 8 Abs. 3 allowance (<=8h: 56 EUR; >8h: 112.50 EUR).")] = None,
        overnight_cost_eur: Annotated[float | None, Field(ge=0, description="Overnight accommodation cost (§ 8 Abs. 3 Nr. 3).")] = None,
    ) -> dict[str, Any]:
        """[GOZ] Calculate § 8 Abs. 2 GOZ Wegegeld (<= 25 km) or § 8 Abs. 3 GOZ Reiseentschädigung (> 25 km)."""
        return goz_calculate_travel_compensation(
            distance_km=distance_km,
            night=night,
            multiple_patients=multiple_patients,
            transport_type=transport_type,
            actual_transport_cost_eur=actual_transport_cost_eur,
            travel_hours=travel_hours,
            overnight_cost_eur=overnight_cost_eur,
        )

    return mcp


def create_app(
    goae_db: GoaeDatabase | None = None,
    goz_db: GozDatabase | None = None,
    cfg: Settings | None = None,
) -> Starlette:
    """Create the Streamable HTTP Starlette ASGI application."""
    cfg = cfg or default_settings
    server = create_server(goae_db=goae_db, goz_db=goz_db, cfg=cfg)
    return server.streamable_http_app(
        streamable_http_path=cfg.mcp_path,
        stateless_http=cfg.mcp_stateless,
        host=cfg.host,
    )


# Export ASGI app for direct deployment with uvicorn (`uvicorn goae_goz_mcp.server:app`)
app = create_app()


def run_server(cfg: Settings | None = None) -> None:
    cfg = cfg or default_settings
    # Fail fast on startup if either SQLite catalog has not been ingested yet
    goae_db = GoaeDatabase(cfg.resolved_goae_db_path())
    goz_db = GozDatabase(cfg.resolved_goz_db_path())
    server = create_server(goae_db=goae_db, goz_db=goz_db, cfg=cfg)
    if cfg.transport == "streamable-http":
        server.run(
            transport="streamable-http",
            host=cfg.host,
            port=cfg.port,
            streamable_http_path=cfg.mcp_path,
            stateless_http=cfg.mcp_stateless,
        )
    else:
        server.run(transport="stdio")


def main() -> None:
    from .cli import serve_main

    serve_main()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_server()
