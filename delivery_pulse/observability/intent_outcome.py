"""Intent vs. Outcome structured audit plugin for AgentOps observability.

Captures paired pre-execution **intent** events (what the agent or tool plans to
do, with sanitized inputs and a correlation ID) and post-execution **outcome**
events (actual status, latency, matched_intent flag, and error/HITL outcome).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from typing_extensions import override

from delivery_pulse.observability.logging import get_logger
from delivery_pulse.observability.pii_redactor import PIIRedactor, get_pii_redactor

logger = get_logger("delivery_pulse.observability.intent_outcome")


@dataclass(slots=True)
class IntentOutcomeRecord:
    """Paired pre-execution intent and post-execution outcome telemetry record."""

    correlation_id: str
    kind: str  # "agent" | "tool"
    target_name: str
    agent_name: str
    intended_action: str
    sanitized_inputs: dict[str, Any] = field(default_factory=dict)
    outcome_status: str = "pending"
    matched_intent: bool = False
    latency_ms: float = 0.0
    outcome_summary: str = ""


class IntentOutcomeAuditPlugin(BasePlugin):
    """ADK global plugin logging paired Intent (before) and Outcome (after) events."""

    def __init__(
        self,
        *,
        redactor: PIIRedactor | None = None,
        max_retained_records: int = 200,
        name: str = "intent_outcome_audit_plugin",
    ) -> None:
        super().__init__(name=name)
        self._redactor = redactor or get_pii_redactor()
        self._max_retained_records = max_retained_records
        self._pending_tools: dict[str, tuple[IntentOutcomeRecord, float]] = {}
        self._pending_agents: dict[str, tuple[IntentOutcomeRecord, float]] = {}
        self._completed_records: list[IntentOutcomeRecord] = []

    @property
    def completed_records(self) -> list[IntentOutcomeRecord]:
        """Return completed paired intent-vs-outcome audit records."""
        return list(self._completed_records)

    def clear_records(self) -> None:
        """Reset retained in-memory audit records (primarily for tests)."""
        self._completed_records.clear()
        self._pending_tools.clear()
        self._pending_agents.clear()

    def _append_completed(self, record: IntentOutcomeRecord) -> None:
        self._completed_records.append(record)
        if len(self._completed_records) > self._max_retained_records:
            del self._completed_records[: len(self._completed_records) - self._max_retained_records]

    @override
    async def before_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        corr_id = f"ag-{uuid.uuid4().hex[:10]}"
        key = f"{getattr(callback_context, 'invocation_id', id(callback_context))}:{agent.name}"
        intended = f"Execute {type(agent).__name__} '{agent.name}'"
        record = IntentOutcomeRecord(
            correlation_id=corr_id,
            kind="agent",
            target_name=agent.name,
            agent_name=agent.name,
            intended_action=intended,
        )
        self._pending_agents[key] = (record, time.perf_counter())
        logger.info(
            "agent_intent",
            correlation_id=corr_id,
            agent_name=agent.name,
            agent_type=type(agent).__name__,
            intended_action=intended,
        )
        return None

    @override
    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        key = f"{getattr(callback_context, 'invocation_id', id(callback_context))}:{agent.name}"
        pending = self._pending_agents.pop(key, None)
        if pending is None:
            return None
        record, start_ts = pending
        record.latency_ms = round((time.perf_counter() - start_ts) * 1000.0, 2)
        record.outcome_status = "completed"
        record.matched_intent = True
        record.outcome_summary = f"Agent '{agent.name}' finished normally."
        self._append_completed(record)

        logger.info(
            "agent_outcome",
            correlation_id=record.correlation_id,
            agent_name=record.agent_name,
            intended_action=record.intended_action,
            status=record.outcome_status,
            matched_intent=record.matched_intent,
            latency_ms=record.latency_ms,
        )
        return None

    @override
    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        call_id = str(getattr(tool_context, "function_call_id", None) or uuid.uuid4().hex[:10])
        key = f"{tool.name}:{call_id}"
        sanitized_args = self._redactor.redact_value(tool_args)
        agent_name = str(getattr(tool_context, "agent_name", "unknown"))
        intended = f"Invoke tool '{tool.name}' with args keys {sorted(sanitized_args.keys())}"

        record = IntentOutcomeRecord(
            correlation_id=call_id,
            kind="tool",
            target_name=tool.name,
            agent_name=agent_name,
            intended_action=intended,
            sanitized_inputs=sanitized_args,
        )
        self._pending_tools[key] = (record, time.perf_counter())

        logger.info(
            "tool_intent",
            correlation_id=call_id,
            agent_name=agent_name,
            tool_name=tool.name,
            intended_action=intended,
            sanitized_args=sanitized_args,
        )
        return None

    @override
    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        call_id = str(getattr(tool_context, "function_call_id", None) or "")
        key = f"{tool.name}:{call_id}"
        pending = self._pending_tools.pop(key, None)
        if pending is None:
            # Match fallback if function_call_id was synthetic.
            matching_keys = [k for k in self._pending_tools if k.startswith(f"{tool.name}:")]
            if matching_keys:
                pending = self._pending_tools.pop(matching_keys[-1])
        if pending is None:
            return None

        record, start_ts = pending
        record.latency_ms = round((time.perf_counter() - start_ts) * 1000.0, 2)
        sanitized_result = self._redactor.redact_value(result)

        status = (
            str(sanitized_result.get("status", "ok"))
            if isinstance(sanitized_result, dict)
            else "ok"
        )
        record.outcome_status = status
        record.matched_intent = status in {
            "ok",
            "dispatched",
            "queued_async",
            "submitted_for_finance_signoff",
        }
        record.outcome_summary = str(sanitized_result)[:240]
        self._append_completed(record)

        # Persist compact audit trail into ADK session state for inspection.
        if hasattr(tool_context, "state"):
            trail = list(tool_context.state.get("intent_outcome_audit_trail", []))
            trail.append(
                {
                    "correlation_id": record.correlation_id,
                    "tool": record.target_name,
                    "status": record.outcome_status,
                    "matched_intent": record.matched_intent,
                    "latency_ms": record.latency_ms,
                }
            )
            tool_context.state["intent_outcome_audit_trail"] = trail[-30:]

        logger.info(
            "tool_outcome",
            correlation_id=record.correlation_id,
            agent_name=record.agent_name,
            tool_name=tool.name,
            intended_action=record.intended_action,
            status=record.outcome_status,
            matched_intent=record.matched_intent,
            latency_ms=record.latency_ms,
        )
        return None

    @override
    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        call_id = str(getattr(tool_context, "function_call_id", None) or "")
        key = f"{tool.name}:{call_id}"
        pending = self._pending_tools.pop(key, None)
        if pending is not None:
            record, start_ts = pending
            record.latency_ms = round((time.perf_counter() - start_ts) * 1000.0, 2)
            record.outcome_status = "exception"
            record.matched_intent = False
            record.outcome_summary = self._redactor.redact_text(str(error)).redacted_text[:240]
            self._append_completed(record)
            logger.error(
                "tool_outcome",
                correlation_id=record.correlation_id,
                agent_name=record.agent_name,
                tool_name=tool.name,
                status="exception",
                matched_intent=False,
                latency_ms=record.latency_ms,
                error=record.outcome_summary,
            )
        return None
