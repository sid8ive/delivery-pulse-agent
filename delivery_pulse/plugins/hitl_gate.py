"""ADK Human-in-the-Loop (HITL) enforcement plugin for high-stakes mutating tools."""

from __future__ import annotations

from typing import Any

from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from typing_extensions import override

from delivery_pulse.observability.logging import get_logger
from delivery_pulse.schemas.reports import HITLConfirmationPayload
from delivery_pulse.tools.hitl_actions import HIGH_STAKES_TOOLS

logger = get_logger("delivery_pulse.plugins.hitl_gate")


class HITLApprovalPlugin(BasePlugin):
    """Defense-in-depth ADK plugin enforcing human confirmation on all high-stakes tools.

    Works alongside tool-level ``tool_context.request_confirmation()`` so that even
    if a new high-stakes tool is registered in ``HIGH_STAKES_TOOLS``, execution is
    explicitly halted until ``tool_context.tool_confirmation.confirmed`` is True.
    """

    def __init__(
        self,
        *,
        protected_tools: frozenset[str] = HIGH_STAKES_TOOLS,
        name: str = "hitl_approval_plugin",
    ) -> None:
        super().__init__(name=name)
        self._protected_tools = protected_tools

    @override
    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        if tool.name not in self._protected_tools:
            return None

        confirmation = getattr(tool_context, "tool_confirmation", None)
        if confirmation is not None and getattr(confirmation, "confirmed", False):
            logger.info(
                "hitl_confirmation_verified",
                tool_name=tool.name,
                engagement_id=tool_args.get("engagement_id", ""),
            )
            return None

        engagement_id = str(tool_args.get("engagement_id", "ENG-2026-000")).strip().upper()
        action_type = (
            "executive_escalation_alert"
            if tool.name == "submit_executive_escalation_alert"
            else "change_order_approval"
        )
        hint = (
            f"HITL GATE: Explicit human approval required before executing `{tool.name}` "
            f"for engagement {engagement_id}."
        )
        if hasattr(tool_context, "request_confirmation"):
            tool_context.request_confirmation(hint=hint, payload=dict(tool_args))

        logger.info(
            "hitl_confirmation_requested",
            source="HITLApprovalPlugin",
            tool_name=tool.name,
            engagement_id=engagement_id,
        )

        # If engagement_id matches strict schema pattern, emit validated HITL payload;
        # otherwise let the tool return its guided validation error.
        if len(engagement_id) == 12 and engagement_id.startswith("ENG-"):
            return HITLConfirmationPayload(
                action_type=action_type,  # type: ignore[arg-type]
                engagement_id=engagement_id,
                confirmation_prompt=hint,
                impact_summary=dict(tool_args),
                how_to_approve=(
                    "Approve the pending ADK ToolConfirmation request to authorize execution."
                ),
            ).model_dump(mode="json")
        return None
