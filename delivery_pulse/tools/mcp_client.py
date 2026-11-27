"""ADK McpToolset factory connecting to the Synthetic PSA FastMCP server."""

from __future__ import annotations

import sys

from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import (
    StdioConnectionParams,
    StreamableHTTPConnectionParams,
)
from mcp import StdioServerParameters

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.security.secrets import get_secret_provider

PSA_MCP_TOOL_FILTER: list[str] = [
    "list_active_engagements",
    "fetch_engagement_overview",
    "list_engagement_staffing_allocations",
    "list_engagement_timecard_entries",
    "list_engagement_milestones",
    "fetch_sow_baseline_estimate",
    "evaluate_engagement_health_rules",
    "compute_margin_and_burn_forecast",
]


def build_psa_mcp_toolset(settings: Settings | None = None) -> McpToolset:
    """Construct an ADK ``McpToolset`` for the synthetic PSA MCP server.

    Supports both Streamable HTTP (for Cloud Run / Docker Compose deployment,
    with bearer token injected securely via ``SecretProvider``) and stdio
    subprocess transport for local integration testing.
    """
    cfg = settings or get_settings()

    if cfg.psa_mcp_transport == "stdio":
        return McpToolset(
            connection_params=StdioConnectionParams(
                server_params=StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "mcp_server.psa_mcp_server", "--transport", "stdio"],
                ),
                timeout=15.0,
            ),
            tool_filter=PSA_MCP_TOOL_FILTER,
        )

    headers: dict[str, str] = {}
    token = get_secret_provider().get_secret(
        cfg.psa_mcp_auth_token_secret_name,
        env_var="PSA_MCP_AUTH_TOKEN",
        required=False,
    )
    if token is not None:
        headers["Authorization"] = f"Bearer {token.get_secret_value()}"

    return McpToolset(
        connection_params=StreamableHTTPConnectionParams(
            url=cfg.psa_mcp_server_url,
            headers=headers or None,
            timeout=15.0,
        ),
        tool_filter=PSA_MCP_TOOL_FILTER,
    )
