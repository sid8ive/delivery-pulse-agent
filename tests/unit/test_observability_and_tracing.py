"""Unit tests for OpenTelemetry distributed spans, Intent-vs-Outcome audit, and JSON logging."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from delivery_pulse.config import Settings
from delivery_pulse.observability.intent_outcome import IntentOutcomeAuditPlugin
from delivery_pulse.observability.logging import configure_logging, get_logger
from delivery_pulse.observability.tracing import OpenTelemetryTracingPlugin
from tests.conftest import FakeToolContext


@pytest.mark.asyncio
async def test_otel_tracing_plugin_emits_linked_run_agent_model_and_tool_spans() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("delivery_pulse.test")

    plugin = OpenTelemetryTracingPlugin(tracer=tracer)
    inv_ctx = SimpleNamespace(
        invocation_id="inv-trace-1",
        app_name="delivery_pulse",
        session=SimpleNamespace(id="sess-trace-1"),
    )
    cb_ctx = SimpleNamespace(invocation_id="inv-trace-1", agent_name="health_rules_auditor")
    fake_agent = SimpleNamespace(name="health_rules_auditor")
    fake_tool = SimpleNamespace(name="evaluate_engagement_health_rules")
    tool_ctx = FakeToolContext(function_call_id="call-trace-1")

    await plugin.before_run_callback(invocation_context=inv_ctx)  # type: ignore[arg-type]
    await plugin.before_agent_callback(agent=fake_agent, callback_context=cb_ctx)  # type: ignore[arg-type]
    await plugin.before_model_callback(
        callback_context=cb_ctx,  # type: ignore[arg-type]
        llm_request=LlmRequest(model="gemini-flash-latest"),
    )
    await plugin.after_model_callback(
        callback_context=cb_ctx,  # type: ignore[arg-type]
        llm_response=LlmResponse(
            usage_metadata=SimpleNamespace(prompt_token_count=120, candidates_token_count=45)  # type: ignore[arg-type]
        ),
    )
    await plugin.before_tool_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={"engagement_id": "ENG-2026-002"},
        tool_context=tool_ctx,  # type: ignore[arg-type]
    )
    await plugin.after_tool_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={"engagement_id": "ENG-2026-002"},
        tool_context=tool_ctx,  # type: ignore[arg-type]
        result={"status": "ok", "computed_rag_status": "RED"},
    )
    await plugin.after_agent_callback(agent=fake_agent, callback_context=cb_ctx)  # type: ignore[arg-type]
    await plugin.after_run_callback(invocation_context=inv_ctx)  # type: ignore[arg-type]

    spans = exporter.get_finished_spans()
    names = [s.name for s in spans]
    assert "delivery_pulse.run" in names
    assert "gen_ai.agent.health_rules_auditor" in names
    assert "gen_ai.chat.gemini-flash-latest" in names
    assert "gen_ai.tool.evaluate_engagement_health_rules" in names

    # All child spans share the same distributed trace_id
    trace_ids = {s.context.trace_id for s in spans}
    assert len(trace_ids) == 1


@pytest.mark.asyncio
async def test_intent_outcome_audit_plugin_pairs_intent_and_outcome_with_pii_redaction() -> None:
    plugin = IntentOutcomeAuditPlugin()
    fake_tool = SimpleNamespace(name="save_engagement_governance_note")
    tool_ctx = FakeToolContext(function_call_id="corr-42")

    await plugin.before_tool_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={
            "engagement_id": "ENG-2026-002",
            "note_text": "Contact lead@example.com for approval",
        },
        tool_context=tool_ctx,  # type: ignore[arg-type]
    )
    await plugin.after_tool_callback(
        tool=fake_tool,  # type: ignore[arg-type]
        tool_args={"engagement_id": "ENG-2026-002"},
        tool_context=tool_ctx,  # type: ignore[arg-type]
        result={"status": "queued_async", "job_id": "memjob-1"},
    )

    assert len(plugin.completed_records) == 1
    rec = plugin.completed_records[0]
    assert rec.correlation_id == "corr-42"
    assert rec.matched_intent is True
    assert rec.outcome_status == "queued_async"
    assert "lead@example.com" not in str(rec.sanitized_inputs)
    assert "[REDACTED_EMAIL]" in str(rec.sanitized_inputs)
    assert len(tool_ctx.state["intent_outcome_audit_trail"]) == 1


def test_structured_json_logging_outputs_valid_json_and_scrubs_pii(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(Settings(log_format="json", log_level="INFO"), force=True)
    log = get_logger("test.structured")
    log.info("audit_log_check", user_email="leak@example.com", engagement_id="ENG-2026-001")

    captured = capsys.readouterr().out.strip().splitlines()[-1]
    parsed = json.loads(captured)
    assert parsed["event"] == "audit_log_check"
    assert parsed["severity"] == "INFO"
    assert parsed["user_email"] == "[REDACTED_EMAIL]"
    assert parsed["engagement_id"] == "ENG-2026-001"
