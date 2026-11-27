"""Standalone FastMCP server exposing DeliveryPulse's synthetic PSA data over MCP.

Can run over either Streamable HTTP (for Cloud Run / Docker Compose deployment)
or stdio (for local ADK ``McpToolset`` subprocess integration). Uses the exact
same strict Pydantic schemas and guided error recovery as in-process tools.

Run locally:
    uv run python -m mcp_server.psa_mcp_server --transport streamable-http --port 8081
"""

from __future__ import annotations

import argparse
from typing import Any

from fastmcp import FastMCP

from delivery_pulse.observability.logging import configure_logging, get_logger
from delivery_pulse.tools.analytics_tools import (
    compute_margin_and_burn_forecast,
    evaluate_engagement_health_rules,
)
from delivery_pulse.tools.psa_tools import (
    fetch_engagement_overview,
    fetch_sow_baseline_estimate,
    list_active_engagements,
    list_engagement_milestones,
    list_engagement_staffing_allocations,
    list_engagement_timecard_entries,
)

logger = get_logger("delivery_pulse.mcp_server")

mcp = FastMCP(
    name="northstar-synthetic-psa-mcp",
    instructions=(
        "Synthetic Professional Services Automation (PSA) Model Context Protocol server "
        "serving fictional Northstar Consulting Partners engagement, staffing, timecard, "
        "milestone, SOW baseline, and deterministic governance rule tools."
    ),
)


@mcp.tool(name="list_active_engagements")
def mcp_list_active_engagements(
    stage_filter: str | None = None,
    rag_filter: str | None = None,
) -> dict[str, Any]:
    """List active synthetic engagements with optional stage or RAG status filters."""
    return list_active_engagements(stage_filter=stage_filter, rag_filter=rag_filter)


@mcp.tool(name="fetch_engagement_overview")
def mcp_fetch_engagement_overview(engagement_id: str) -> dict[str, Any]:
    """Fetch commercial metadata, sponsor, and RAG status for an ENG-YYYY-NNN engagement."""
    return fetch_engagement_overview(engagement_id=engagement_id)


@mcp.tool(name="list_engagement_staffing_allocations")
def mcp_list_engagement_staffing_allocations(engagement_id: str) -> dict[str, Any]:
    """List consultant allocations, rates, and overallocation flags for an engagement."""
    return list_engagement_staffing_allocations(engagement_id=engagement_id)


@mcp.tool(name="list_engagement_timecard_entries")
def mcp_list_engagement_timecard_entries(
    engagement_id: str,
    include_drafts: bool = True,
    max_entries: int = 50,
) -> dict[str, Any]:
    """List bounded weekly timecards and approved vs. unapproved hour totals."""
    return list_engagement_timecard_entries(
        engagement_id=engagement_id,
        include_drafts=include_drafts,
        max_entries=max_entries,
    )


@mcp.tool(name="list_engagement_milestones")
def mcp_list_engagement_milestones(engagement_id: str) -> dict[str, Any]:
    """List contractual milestones including completed, overdue, and undated counts."""
    return list_engagement_milestones(engagement_id=engagement_id)


@mcp.tool(name="fetch_sow_baseline_estimate")
def mcp_fetch_sow_baseline_estimate(engagement_id: str) -> dict[str, Any]:
    """Fetch approved SOW baseline hours, budget, and cost structure (or NOT_APPLICABLE note)."""
    return fetch_sow_baseline_estimate(engagement_id=engagement_id)


@mcp.tool(name="evaluate_engagement_health_rules")
def mcp_evaluate_engagement_health_rules(
    engagement_id: str,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Execute the deterministic 8-rule Delivery Governance (DG-01..DG-08) audit engine."""
    return evaluate_engagement_health_rules(
        engagement_id=engagement_id,
        as_of_date=as_of_date,
    )


@mcp.tool(name="compute_margin_and_burn_forecast")
def mcp_compute_margin_and_burn_forecast(
    engagement_id: str,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Compute deterministic hours burn %, gross margin %, and estimate-at-completion overrun."""
    return compute_margin_and_burn_forecast(
        engagement_id=engagement_id,
        as_of_date=as_of_date,
    )


def main() -> None:
    """CLI entrypoint for launching the synthetic PSA MCP server."""
    configure_logging()
    parser = argparse.ArgumentParser(description="Run Northstar Synthetic PSA MCP Server.")
    parser.add_argument(
        "--transport",
        choices=["streamable-http", "stdio"],
        default="streamable-http",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()

    logger.info(
        "starting_psa_mcp_server",
        transport=args.transport,
        host=args.host,
        port=args.port,
    )
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
