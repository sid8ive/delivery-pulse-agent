"""Integration tests verifying the standalone synthetic PSA FastMCP server tools."""

from __future__ import annotations

import pytest
from fastmcp import Client

from mcp_server.psa_mcp_server import mcp


@pytest.mark.asyncio
async def test_psa_mcp_server_exposes_all_expected_tools_and_returns_valid_data() -> None:
    async with Client(mcp) as client:
        tools = await client.list_tools()
        tool_names = {t.name for t in tools}
        assert {
            "list_active_engagements",
            "fetch_engagement_overview",
            "list_engagement_staffing_allocations",
            "list_engagement_timecard_entries",
            "list_engagement_milestones",
            "fetch_sow_baseline_estimate",
            "evaluate_engagement_health_rules",
            "compute_margin_and_burn_forecast",
        }.issubset(tool_names)

        res = await client.call_tool(
            "evaluate_engagement_health_rules",
            {"engagement_id": "ENG-2026-002"},
        )
        text = str(res)
        assert "RED" in text
        assert "ENG-2026-002" in text

        err_res = await client.call_tool(
            "fetch_engagement_overview",
            {"engagement_id": "invalid-id"},
        )
        assert "INVALID_ENGAGEMENT_ID" in str(err_res)
