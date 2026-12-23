"""Deterministic GOÄ fee, tariff, inpatient reduction (§ 6a), and travel (§§ 8–9) calculations."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .constants import (
    DM_PER_EUR,
    PUNKTWERT_EUR,
    RATE_FRAMES,
    REISE_ABSENCE_GT_8H_DM,
    REISE_ABSENCE_LE_8H_DM,
    REISE_KM_DM,
    WEGEGELD_TIERS,
)

CENT = Decimal("0.01")


def round_eur(amount: Decimal) -> Decimal:
    """Round to Euro cents using GOÄ § 5 Abs. 1 Satz 4 (half-up)."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def dm_to_eur(dm: Decimal) -> Decimal:
    """Convert statutory DM amount to EUR rounded to cents."""
    return round_eur(dm / DM_PER_EUR)


def compute_fee_eur(points: int | Decimal, factor: Decimal = Decimal("1.0")) -> Decimal:
    """Compute GOÄ fee in EUR: round_half_up(points * 0.0582873 * factor).

    Note: Under § 5 Abs. 1 GOÄ, the unrounded base fee (Punktzahl × Punktwert) is multiplied
    by the Steigerungsfaktor and then rounded half-up to the nearest cent.
    """
    raw = Decimal(points) * PUNKTWERT_EUR * factor
    return round_eur(raw)


def compute_fee_schedule(points: int, rate_frame: str) -> dict[str, Any]:
    """Return full EUR fee breakdown for a GOÄ item across standard & PKV special tariffs."""
    frame = RATE_FRAMES.get(rate_frame, RATE_FRAMES["standard"])
    base_1x = compute_fee_eur(points, Decimal("1.0"))
    threshold = compute_fee_eur(points, frame.threshold_factor)
    max_fee = compute_fee_eur(points, frame.max_factor)
    basis = compute_fee_eur(points, frame.basis_max_factor)
    standard = compute_fee_eur(points, frame.standard_max_factor)

    return {
        "points": points,
        "point_value_eur": float(PUNKTWERT_EUR),
        "rate_frame": frame.name,
        "rate_frame_label": frame.label_de,
        "legal_basis": frame.legal_basis,
        "single_factor_only": frame.name == "fixed_1_0",
        "factors": {
            "min": float(frame.min_factor),
            "threshold_regelhoechstsatz": float(frame.threshold_factor),
            "max_hoechstsatz": float(frame.max_factor),
            "basistarif_max": float(frame.basis_max_factor),
            "standardtarif_max": float(frame.standard_max_factor),
        },
        "fees_eur": {
            "1.0x": float(base_1x),
            "threshold": float(threshold),
            "max": float(max_fee),
            "basistarif_max": float(basis),
            "standardtarif_max": float(standard),
        },
    }


def validate_factor(
    rate_frame: str,
    factor: Decimal,
    tariff: str = "normal",
) -> dict[str, Any]:
    """Validate a Steigerungsfaktor against GOÄ § 5 / § 5b / Basistarif rules."""
    frame = RATE_FRAMES.get(rate_frame, RATE_FRAMES["standard"])
    warnings: list[str] = []
    requires_justification = False
    valid = True

    if factor < frame.min_factor:
        if tariff == "basis" and rate_frame == "lab" and factor >= Decimal("0.9"):
            pass
        else:
            valid = False
            warnings.append(
                f"Factor {factor} is below minimum {frame.min_factor} ({frame.legal_basis})."
            )

    if rate_frame == "fixed_1_0" and factor != Decimal("1.0"):
        valid = False
        warnings.append(
            "This Zuschlag/Ergänzungsleistung is only billable at 1.0x (Einfachsatz)."
        )

    if tariff == "normal":
        if factor > frame.max_factor:
            valid = False
            warnings.append(
                f"Factor {factor} exceeds Höchstsatz {frame.max_factor} ({frame.legal_basis}). "
                "Exceeding the Höchstsatz requires a prior written Honorarvereinbarung (§ 2 GOÄ)."
            )
        elif factor > frame.threshold_factor:
            requires_justification = True
            warnings.append(
                f"Factor {factor} exceeds Regelhöchstsatz {frame.threshold_factor}. "
                "Written patient-specific justification (Begründung) is required on the invoice "
                "(§ 5 Abs. 2, § 12 Abs. 3 GOÄ)."
            )
    elif tariff == "basis":
        if factor > frame.basis_max_factor:
            valid = False
            warnings.append(
                f"Factor {factor} exceeds PKV Basistarif cap {frame.basis_max_factor}."
            )
    elif tariff == "standard":
        if factor > frame.standard_max_factor:
            valid = False
            warnings.append(
                f"Factor {factor} exceeds PKV Standardtarif cap {frame.standard_max_factor} "
                f"(statutory § 5b GOÄ: {frame.standard_statutory_factor})."
            )
    else:
        valid = False
        warnings.append(f"Unknown tariff '{tariff}'. Expected 'normal', 'basis', or 'standard'.")

    return {
        "valid": valid,
        "requires_justification": requires_justification,
        "warnings": warnings,
    }


def apply_inpatient_reduction(
    amount_eur: Decimal,
    code: str,
    inpatient_mode: str | None = None,
) -> tuple[Decimal, Decimal]:
    """Apply § 6a GOÄ inpatient fee reduction if requested.

    inpatient_mode:
      - None / 'outpatient': no reduction
      - 'hospital' (25% reduction, § 6a Abs. 1 Satz 1)
      - 'belegarzt' (15% reduction, § 6a Abs. 1 Satz 2)
    Zuschlag J is explicitly exempt (§ 6a Abs. 1 Satz 3).
    Returns (final_amount_eur, reduction_eur).
    """
    if not inpatient_mode or inpatient_mode == "outpatient":
        return amount_eur, Decimal("0.00")
    if code.strip().upper() == "J":
        return amount_eur, Decimal("0.00")

    if inpatient_mode == "hospital":
        pct = Decimal("0.25")
    elif inpatient_mode == "belegarzt":
        pct = Decimal("0.15")
    else:
        raise ValueError("inpatient_mode must be None, 'outpatient', 'hospital', or 'belegarzt'")

    reduction = round_eur(amount_eur * pct)
    return round_eur(amount_eur - reduction), reduction


def calculate_travel_compensation(
    distance_km: float,
    night: bool = False,
    multiple_patients: int = 1,
    transport_type: str = "car",
    actual_transport_cost_eur: float | None = None,
    travel_hours: float | None = None,
    overnight_cost_eur: float | None = None,
) -> dict[str, Any]:
    """Calculate § 8 GOÄ Wegegeld (<= 25 km radius) or § 9 GOÄ Reiseentschädigung (> 25 km)."""
    if distance_km < 0:
        raise ValueError("distance_km must be >= 0")
    if multiple_patients < 1:
        raise ValueError("multiple_patients must be >= 1")

    dist = Decimal(str(distance_km))

    if dist <= Decimal("25"):
        # § 8 GOÄ Wegegeld
        selected_dm = Decimal("0")
        tier_label = ""
        for max_km, day_dm, night_dm in WEGEGELD_TIERS:
            if dist <= max_km:
                selected_dm = night_dm if night else day_dm
                tier_label = f"Radius <= {max_km} km ({'Nacht 20–8 Uhr' if night else 'Tag'})"
                break

        total_eur = dm_to_eur(selected_dm)
        per_patient_eur = round_eur(total_eur / Decimal(multiple_patients))
        return {
            "paragraph": "§ 8 GOÄ (Wegegeld)",
            "distance_km": distance_km,
            "night": night,
            "tier": tier_label,
            "multiple_patients": multiple_patients,
            "total_eur": float(total_eur),
            "per_patient_eur": float(per_patient_eur),
            "note": (
                "Bei Besuch mehrerer Patienten in derselben häuslichen Gemeinschaft oder einem Heim "
                "ist das Wegegeld insgesamt nur einmal und anteilig berechnungsfähig (§ 8 Abs. 3 GOÄ)."
                if multiple_patients > 1
                else "Radius um die Praxisstelle bzw. Wohnung des Arztes (§ 8 Abs. 1–2 GOÄ)."
            ),
        }

    # § 9 GOÄ Reiseentschädigung (> 25 km one-way distance)
    notes: list[str] = [
        "Bei mehr als 25 km Entfernung tritt Reiseentschädigung nach § 9 GOÄ an die Stelle des Wegegeldes."
    ]
    if transport_type == "car":
        # § 9 Abs. 2 Nr. 1: 50 Pfennig (~0.26 EUR) per driven km (round trip = 2 * distance_km)
        driven_km = dist * Decimal("2")
        km_rate_eur = dm_to_eur(REISE_KM_DM)  # 0.26 EUR
        transport_eur = round_eur(driven_km * km_rate_eur)
        transport_detail = f"{float(driven_km)} km (Hin- und Rückfahrt) × {float(km_rate_eur):.2f} €"
    else:
        if actual_transport_cost_eur is None:
            transport_eur = Decimal("0.00")
            transport_detail = "Tatsächliche Aufwendungen für andere Verkehrsmittel (nicht angegeben)"
            notes.append("Pass actual_transport_cost_eur for public transport / taxi / flight expenses.")
        else:
            transport_eur = round_eur(Decimal(str(actual_transport_cost_eur)))
            transport_detail = f"Tatsächliche Fahrtkosten: {float(transport_eur):.2f} €"

    absence_eur = Decimal("0.00")
    absence_detail = "Nicht berechnet (travel_hours nicht angegeben)"
    if travel_hours is not None and travel_hours > 0:
        if travel_hours <= 8:
            absence_eur = dm_to_eur(REISE_ABSENCE_LE_8H_DM)
            absence_detail = f"Abwesenheit <= 8 Std.: {float(absence_eur):.2f} €"
        else:
            absence_eur = dm_to_eur(REISE_ABSENCE_GT_8H_DM)
            absence_detail = f"Abwesenheit > 8 Std.: {float(absence_eur):.2f} €"

    overnight_eur = (
        round_eur(Decimal(str(overnight_cost_eur)))
        if overnight_cost_eur and overnight_cost_eur > 0
        else Decimal("0.00")
    )

    total_eur = round_eur(transport_eur + absence_eur + overnight_eur)
    per_patient_eur = round_eur(total_eur / Decimal(multiple_patients))

    return {
        "paragraph": "§ 9 GOÄ (Reiseentschädigung)",
        "distance_km_one_way": distance_km,
        "transport_type": transport_type,
        "breakdown_eur": {
            "transport": float(transport_eur),
            "transport_detail": transport_detail,
            "absence_allowance": float(absence_eur),
            "absence_detail": absence_detail,
            "overnight": float(overnight_eur),
        },
        "multiple_patients": multiple_patients,
        "total_eur": float(total_eur),
        "per_patient_eur": float(per_patient_eur),
        "notes": notes,
    }
