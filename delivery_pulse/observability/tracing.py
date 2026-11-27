"""OpenTelemetry distributed tracing setup and GenAI semantic ADK tracing plugin.

Links parent-child spans end-to-end across HTTP/A2A requests -> ADK Runner ->
Multi-Agent workflows (Coordinator / Parallel / Sequential / Loop) -> Gemini
LLM calls -> Tool executions, using OpenTelemetry GenAI semantic conventions
and automatic PII scrubbing on span attributes.
"""

from __future__ import annotations

import importlib
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from typing_extensions import override

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.observability.logging import get_logger
from delivery_pulse.observability.pii_redactor import PIIRedactor, get_pii_redactor

logger = get_logger("delivery_pulse.observability.tracing")

_TRACER_PROVIDER: TracerProvider | None = None
_IN_MEMORY_EXPORTER: InMemorySpanExporter | None = None


def configure_tracing(
    settings: Settings | None = None,
    *,
    exporter_override: SpanExporter | None = None,
    force: bool = False,
) -> TracerProvider:
    """Configure OpenTelemetry ``TracerProvider`` for Cloud Trace, OTLP, console, or tests."""
    global _TRACER_PROVIDER, _IN_MEMORY_EXPORTER
    if _TRACER_PROVIDER is not None and not force:
        return _TRACER_PROVIDER

    cfg = settings or get_settings()
    resource = Resource.create(
        {
            "service.name": cfg.otel_service_name,
            "service.version": "0.1.0",
            "deployment.environment": cfg.app_env,
        }
    )
    provider = TracerProvider(resource=resource)

    exporter: SpanExporter | None = exporter_override
    use_simple_processor = exporter_override is not None

    if exporter is None:
        if cfg.otel_exporter == "in_memory":
            _IN_MEMORY_EXPORTER = InMemorySpanExporter()
            exporter = _IN_MEMORY_EXPORTER
            use_simple_processor = True
        elif cfg.otel_exporter == "console":
            exporter = ConsoleSpanExporter()
            use_simple_processor = True
        elif cfg.otel_exporter == "otlp":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(endpoint=cfg.otel_exporter_otlp_endpoint)
        elif cfg.otel_exporter == "cloud_trace":
            try:
                gcp_trace_mod = importlib.import_module("opentelemetry.exporter.cloud_trace")
                exporter = gcp_trace_mod.CloudTraceSpanExporter(
                    project_id=cfg.google_cloud_project or None
                )
            except ImportError:
                logger.warning(
                    "cloud_trace_exporter_unavailable_fallback_console",
                    hint="Install optional GCP extras: `uv sync --extra gcp`.",
                )
                exporter = ConsoleSpanExporter()
                use_simple_processor = True

    if exporter is not None:
        processor = (
            SimpleSpanProcessor(exporter) if use_simple_processor else BatchSpanProcessor(exporter)
        )
        provider.add_span_processor(processor)

    trace.set_tracer_provider(provider)
    _TRACER_PROVIDER = provider
    logger.info(
        "otel_tracing_configured", exporter=cfg.otel_exporter, service=cfg.otel_service_name
    )
    return provider


def get_in_memory_span_exporter() -> InMemorySpanExporter | None:
    """Return the active ``InMemorySpanExporter`` when running in test mode."""
    return _IN_MEMORY_EXPORTER


def get_tracer(name: str = "delivery_pulse") -> Tracer:
    """Return an OpenTelemetry tracer scoped to DeliveryPulse."""
    return trace.get_tracer(name)


class OpenTelemetryTracingPlugin(BasePlugin):
    """ADK global plugin emitting linked OpenTelemetry GenAI spans across runs, agents, LLMs, tools."""

    def __init__(
        self,
        *,
        tracer: Tracer | None = None,
        redactor: PIIRedactor | None = None,
        name: str = "opentelemetry_tracing_plugin",
    ) -> None:
        super().__init__(name=name)
        self._tracer = tracer or get_tracer("delivery_pulse.adk")
        self._redactor = redactor or get_pii_redactor()
        self._active_run_spans: dict[str, tuple[Span, Any]] = {}
        self._active_agent_spans: dict[str, tuple[Span, Any]] = {}
        self._active_model_spans: dict[str, tuple[Span, Any]] = {}
        self._active_tool_spans: dict[str, tuple[Span, Any]] = {}

    @staticmethod
    def _invocation_key(ctx: Any) -> str:
        return str(getattr(ctx, "invocation_id", id(ctx)))

    @override
    async def before_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> types.Content | None:
        key = self._invocation_key(invocation_context)
        span = self._tracer.start_span(
            name="delivery_pulse.run",
            kind=SpanKind.SERVER,
            attributes={
                "gen_ai.system": "google_adk",
                "gen_ai.operation.name": "invoke_agent",
                "delivery_pulse.app_name": getattr(
                    invocation_context, "app_name", "delivery_pulse"
                ),
                "delivery_pulse.session_id": str(
                    getattr(getattr(invocation_context, "session", None), "id", "unknown")
                ),
            },
        )
        token = trace.context_api.attach(trace.set_span_in_context(span))
        self._active_run_spans[key] = (span, token)
        return None

    @override
    async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
        key = self._invocation_key(invocation_context)
        entry = self._active_run_spans.pop(key, None)
        if entry is not None:
            span, token = entry
            span.set_status(Status(StatusCode.OK))
            span.end()
            trace.context_api.detach(token)

    @override
    async def on_run_error_callback(
        self,
        *,
        invocation_context: InvocationContext,
        error: Exception,
    ) -> None:
        key = self._invocation_key(invocation_context)
        entry = self._active_run_spans.pop(key, None)
        if entry is not None:
            span, token = entry
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, str(error)))
            span.end()
            trace.context_api.detach(token)

    @override
    async def before_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        key = f"{self._invocation_key(callback_context)}:{agent.name}"
        span = self._tracer.start_span(
            name=f"gen_ai.agent.{agent.name}",
            kind=SpanKind.INTERNAL,
            attributes={
                "gen_ai.system": "google_adk",
                "gen_ai.agent.name": agent.name,
                "gen_ai.agent.type": type(agent).__name__,
            },
        )
        token = trace.context_api.attach(trace.set_span_in_context(span))
        self._active_agent_spans[key] = (span, token)
        return None

    @override
    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        key = f"{self._invocation_key(callback_context)}:{agent.name}"
        entry = self._active_agent_spans.pop(key, None)
        if entry is not None:
            span, token = entry
            span.set_status(Status(StatusCode.OK))
            span.end()
            trace.context_api.detach(token)
        return None

    @override
    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        agent_name = getattr(callback_context, "agent_name", "unknown")
        key = f"{self._invocation_key(callback_context)}:{agent_name}"
        model_name = str(getattr(llm_request, "model", "") or "unspecified")
        span = self._tracer.start_span(
            name=f"gen_ai.chat.{model_name}",
            kind=SpanKind.CLIENT,
            attributes={
                "gen_ai.system": "vertex_ai",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": model_name,
                "gen_ai.agent.name": agent_name,
                "gen_ai.request.message_count": len(getattr(llm_request, "contents", []) or []),
            },
        )
        token = trace.context_api.attach(trace.set_span_in_context(span))
        self._active_model_spans[key] = (span, token)
        return None

    @override
    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        agent_name = getattr(callback_context, "agent_name", "unknown")
        key = f"{self._invocation_key(callback_context)}:{agent_name}"
        entry = self._active_model_spans.pop(key, None)
        if entry is not None:
            span, token = entry
            usage = getattr(llm_response, "usage_metadata", None)
            if usage is not None:
                in_tokens = getattr(usage, "prompt_token_count", None)
                out_tokens = getattr(usage, "candidates_token_count", None)
                if in_tokens is not None:
                    span.set_attribute("gen_ai.usage.input_tokens", int(in_tokens))
                if out_tokens is not None:
                    span.set_attribute("gen_ai.usage.output_tokens", int(out_tokens))
            span.set_status(Status(StatusCode.OK))
            span.end()
            trace.context_api.detach(token)
        return None

    @override
    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        call_id = str(getattr(tool_context, "function_call_id", None) or id(tool_args))
        key = f"{tool.name}:{call_id}"
        sanitized_args = self._redactor.redact_value(tool_args)
        span = self._tracer.start_span(
            name=f"gen_ai.tool.{tool.name}",
            kind=SpanKind.INTERNAL,
            attributes={
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": tool.name,
                "gen_ai.tool.args_keys": ",".join(sorted(sanitized_args.keys())),
            },
        )
        token = trace.context_api.attach(trace.set_span_in_context(span))
        self._active_tool_spans[key] = (span, token)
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
        call_id = str(getattr(tool_context, "function_call_id", None) or id(tool_args))
        key = f"{tool.name}:{call_id}"
        entry = self._active_tool_spans.pop(key, None)
        if entry is not None:
            span, token = entry
            outcome_status = str(result.get("status", "ok")) if isinstance(result, dict) else "ok"
            span.set_attribute("delivery_pulse.tool.status", outcome_status)
            if outcome_status == "error":
                span.set_attribute(
                    "delivery_pulse.tool.error_code", str(result.get("error_code", ""))
                )
            span.set_status(Status(StatusCode.OK))
            span.end()
            trace.context_api.detach(token)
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
        call_id = str(getattr(tool_context, "function_call_id", None) or id(tool_args))
        key = f"{tool.name}:{call_id}"
        entry = self._active_tool_spans.pop(key, None)
        if entry is not None:
            span, token = entry
            span.record_exception(error)
            span.set_status(Status(StatusCode.ERROR, str(error)))
            span.end()
            trace.context_api.detach(token)
        return None
