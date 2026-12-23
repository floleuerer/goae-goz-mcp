"""Tests for the unified HTTP GOÄ + GOZ FastMCP server."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx
import pytest
from fastmcp import Client

from goae_goz_mcp.goae.db import DEFAULT_DB_PATH as GOAE_DB_PATH, GoaeDatabase
from goae_goz_mcp.goae.pricing import (
    apply_inpatient_reduction as goae_apply_6a,
    calculate_travel_compensation as goae_travel,
    compute_fee_eur as goae_fee,
    compute_fee_schedule as goae_schedule,
    validate_factor as goae_validate,
)
from goae_goz_mcp.goz.db import DEFAULT_DB_PATH as GOZ_DB_PATH, GozDatabase
from goae_goz_mcp.goz.pricing import (
    apply_inpatient_reduction as goz_apply_7,
    calculate_travel_compensation as goz_travel,
    compute_fee_eur as goz_fee,
    compute_fee_schedule as goz_schedule,
    validate_factor as goz_validate,
)
from goae_goz_mcp.server import app, mcp, set_db_paths


def _extract_tool_data(call_result) -> dict:
    if getattr(call_result, "data", None) is not None and isinstance(call_result.data, dict):
        return call_result.data
    if getattr(call_result, "structured_content", None) is not None:
        return call_result.structured_content
    for block in call_result.content:
        if hasattr(block, "text"):
            return json.loads(block.text)
    raise AssertionError(f"Could not extract JSON dict from {call_result}")


class TestPricing:
    def test_goae_pricing_and_rules(self) -> None:
        assert goae_fee(80, Decimal("1.0")) == Decimal("4.66")
        assert goae_fee(80, Decimal("2.3")) == Decimal("10.72")
        assert goae_fee(150, Decimal("3.5")) == Decimal("30.60")
        assert goae_schedule(30, "reduced")["fees_eur"]["threshold"] == 3.15
        assert goae_schedule(60, "lab")["fees_eur"]["max"] == 4.55

        assert goae_validate("standard", Decimal("3.0"))["requires_justification"] is True
        assert goae_validate("fixed_1_0", Decimal("2.3"))["valid"] is False

        assert goae_apply_6a(Decimal("100.00"), "1", "hospital") == (Decimal("75.00"), Decimal("25.00"))
        assert goae_apply_6a(Decimal("100.00"), "J", "hospital") == (Decimal("100.00"), Decimal("0.00"))
        assert goae_travel(distance_km=1.5)["total_eur"] == 3.58
        assert goae_travel(distance_km=40.0, travel_hours=5.0)["total_eur"] == 71.93

    def test_goz_pricing_and_rules(self) -> None:
        assert goz_fee(100, Decimal("1.0")) == Decimal("5.62")
        assert goz_fee(100, Decimal("2.3")) == Decimal("12.94")
        assert goz_fee(100, Decimal("3.5")) == Decimal("19.68")

        pzr = goz_schedule(28, "standard")
        assert pzr["fees_eur"]["threshold"] == 3.62
        assert pzr["fees_eur"]["basistarif_max"] == 3.15
        assert pzr["fees_eur"]["standardtarif_max"] == 2.68

        assert goz_validate("standard", Decimal("2.0"), "basis")["valid"] is True
        assert goz_validate("standard", Decimal("2.3"), "basis")["valid"] is False
        assert goz_validate("fixed_1_0", Decimal("2.3"))["valid"] is False

        assert goz_apply_7(Decimal("100.00"), "belegzahnarzt") == (Decimal("85.00"), Decimal("15.00"))
        assert goz_travel(distance_km=1.5)["total_eur"] == 4.30
        assert goz_travel(distance_km=30.0, travel_hours=4.0)["total_eur"] == 81.20


@pytest.mark.skipif(
    not (GOAE_DB_PATH.exists() and GOZ_DB_PATH.exists()),
    reason="data/goae.db or data/goz.db not built yet",
)
class TestUnifiedMcpServer:
    @pytest.fixture(autouse=True)
    def _configure_dbs(self) -> None:
        set_db_paths(goae_db=GOAE_DB_PATH, goz_db=GOZ_DB_PATH)

    def test_database_spot_checks(self) -> None:
        goae_db = GoaeDatabase(GOAE_DB_PATH)
        assert int(goae_db.get_metadata()["ziffern_count"]) >= 2800
        assert int(goae_db.get_metadata()["analog_count"]) >= 70
        a1007 = goae_db.lookup_code("A 1007")
        assert a1007 is not None
        assert a1007["pricing"]["fees_eur"]["threshold"] == 120.07

        goz_db = GozDatabase(GOZ_DB_PATH)
        assert int(goz_db.get_metadata()["ziffern_count"]) == 215
        assert int(goz_db.get_metadata()["analog_count"]) >= 190
        assert int(goz_db.get_metadata()["beschluesse_count"]) >= 50
        z0110 = goz_db.lookup_ziffer("0110")
        assert z0110 is not None
        assert z0110["pricing"]["single_factor_only"] is True

    def test_all_18_prefixed_tools_and_4_resources(self) -> None:
        async def _run() -> None:
            async with Client(mcp) as client:
                tools = await client.list_tools()
                names = {t.name for t in tools}
                expected = {
                    "goae_search",
                    "goae_lookup_ziffer",
                    "goae_search_analog",
                    "goae_get_abrechnungsempfehlung",
                    "goae_calculate_fee",
                    "goae_check_combinations",
                    "goae_get_section_rules",
                    "goae_get_paragraph",
                    "goae_calculate_travel",
                    "goz_search",
                    "goz_lookup_ziffer",
                    "goz_search_analog",
                    "goz_get_beschluss",
                    "goz_calculate_fee",
                    "goz_check_combinations",
                    "goz_get_section_rules",
                    "goz_get_paragraph",
                    "goz_calculate_travel",
                }
                assert expected == names

                # All 4 resources
                for uri in ("goae://metadata", "goae://sections", "goz://metadata", "goz://sections"):
                    res = await client.read_resource(uri)
                    assert json.loads(res[0].text)

                # GOÄ tools
                s_oct = _extract_tool_data(await client.call_tool("goae_search", {"query": "OCT"}))
                assert len(s_oct["aktuelle_abrechnungsempfehlungen"]) >= 1

                a_kapsel = _extract_tool_data(
                    await client.call_tool("goae_search_analog", {"query": "Kapselendoskopie"})
                )
                assert any(i["code"] == "A 707" for i in a_kapsel["analog_items"])
                slug = s_oct["aktuelle_abrechnungsempfehlungen"][0]["slug"]
                emp = _extract_tool_data(
                    await client.call_tool("goae_get_abrechnungsempfehlung", {"slug": slug})
                )
                assert len(emp["full_text"]) > 100

                z3 = _extract_tool_data(await client.call_tool("goae_lookup_ziffer", {"number": "3"}))
                assert z3["pricing"]["points"] == 150

                calc_goae = _extract_tool_data(
                    await client.call_tool(
                        "goae_calculate_fee",
                        {"items": [{"number": "1", "factor": 2.3}, {"number": "A 36", "factor": 2.3}, {"number": "K 1"}]},
                    )
                )
                assert calc_goae["grand_total_eur"] == pytest.approx(10.72 + 40.22 + 6.99, abs=0.01)

                combo_goae = _extract_tool_data(
                    await client.call_tool("goae_check_combinations", {"numbers": ["A", "B"]})
                )
                assert len(combo_goae["potential_conflicts"]) >= 1

                assert len(_extract_tool_data(await client.call_tool("goae_get_section_rules", {"section": "B"}))["rules"]) >= 1
                assert "§ 6" in _extract_tool_data(await client.call_tool("goae_get_paragraph", {"paragraph": "6"}))["number"]
                assert _extract_tool_data(await client.call_tool("goae_calculate_travel", {"distance_km": 8.0, "night": True}))["total_eur"] == 15.34

                # GOZ tools
                s_pzr = _extract_tool_data(await client.call_tool("goz_search", {"query": "Zahnreinigung"}))
                assert any(z["number"] == "1040" for z in s_pzr["ziffern"])

                z1040 = _extract_tool_data(await client.call_tool("goz_lookup_ziffer", {"number": "1040"}))
                assert z1040["pricing"]["points"] == 28

                a_hyp = _extract_tool_data(await client.call_tool("goz_search_analog", {"query": "Hypnose"}))
                assert a_hyp["analog_items_count"] >= 1

                b02 = _extract_tool_data(await client.call_tool("goz_get_beschluss", {"slug_or_nr": "02"}))
                assert "2197" in b02["title"] or "2197" in b02["full_text"]

                calc_goz = _extract_tool_data(
                    await client.call_tool(
                        "goz_calculate_fee",
                        {"items": [{"number": "0010", "factor": 2.3}, {"number": "0110"}]},
                    )
                )
                assert calc_goz["grand_total_eur"] == pytest.approx(12.94 + 22.50, abs=0.01)

                combo_goz = _extract_tool_data(
                    await client.call_tool("goz_check_combinations", {"numbers": ["2000", "2197"]})
                )
                assert len(combo_goz["relevant_beratungsforum_beschluesse"]) >= 1

                assert len(_extract_tool_data(await client.call_tool("goz_get_section_rules", {"section": "A"}))["rules"]) >= 1
                assert "§ 6" in _extract_tool_data(await client.call_tool("goz_get_paragraph", {"paragraph": "6"}))["number"]
                assert _extract_tool_data(await client.call_tool("goz_calculate_travel", {"distance_km": 4.0, "night": True}))["total_eur"] == 12.30

        asyncio.run(_run())

    def test_http_health_and_mcp_endpoint(self) -> None:
        async def _run() -> None:
            transport = httpx.ASGITransport(app=app)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                    # 1. Health endpoint
                    resp = await client.get("/health")
                    assert resp.status_code == 200
                    data = resp.json()
                    assert data["status"] == "ok"
                    assert data["catalogs"]["goae"]["ready"] is True
                    assert data["catalogs"]["goz"]["ready"] is True

                    # 2. Streamable HTTP MCP initialize handshake at /mcp
                    init_resp = await client.post(
                        "/mcp",
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json, text/event-stream",
                        },
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "protocolVersion": "2025-03-26",
                                "capabilities": {},
                                "clientInfo": {"name": "pytest", "version": "1.0"},
                            },
                        },
                    )
                    assert init_resp.status_code == 200
                    assert "goae-goz-mcp" in init_resp.text

        asyncio.run(_run())
