"""Structured JSON logging powered by structlog with automatic PII scrubbing and OTel context."""

from __future__ import annotations

import logging
import sys
from collections.abc import MutableMapping
from typing import Any, cast

import structlog
from opentelemetry import trace

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.observability.pii_redactor import PIIRedactor, get_pii_redactor

_CONFIGURED = False


def _inject_otel_trace_context(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Attach active OpenTelemetry trace_id and span_id to every structured log event."""
    span = trace.get_current_span()
    span_ctx = span.get_span_context() if span is not None else None
    if span_ctx is not None and span_ctx.is_valid:
        event_dict.setdefault("trace_id", format(span_ctx.trace_id, "032x"))
        event_dict.setdefault("span_id", format(span_ctx.span_id, "016x"))
    return event_dict


def _map_cloud_logging_severity(
    _logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Map log levels to Google Cloud Logging severity names."""
    level = str(event_dict.get("level", method_name)).upper()
    mapping = {
        "DEBUG": "DEBUG",
        "INFO": "INFO",
        "WARN": "WARNING",
        "WARNING": "WARNING",
        "ERROR": "ERROR",
        "CRITICAL": "CRITICAL",
    }
    event_dict["severity"] = mapping.get(level, "INFO")
    return event_dict


def _make_pii_scrubbing_processor(redactor: PIIRedactor) -> Any:
    """Return a structlog processor that scrubs PII from every log event before serialization."""

    def _scrub_pii(
        _logger: Any,
        _method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> MutableMapping[str, Any]:
        return {k: redactor.redact_value(v, key_name=str(k)) for k, v in event_dict.items()}

    return _scrub_pii


def configure_logging(
    settings: Settings | None = None,
    *,
    redactor: PIIRedactor | None = None,
    force: bool = False,
) -> None:
    """Configure application-wide structured JSON logging with PII redaction."""
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    cfg = settings or get_settings()
    active_redactor = redactor or get_pii_redactor()
    numeric_level = getattr(logging, cfg.log_level.upper(), logging.INFO)

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=numeric_level,
        force=True,
    )

    renderer: Any = (
        structlog.processors.JSONRenderer(sort_keys=True)
        if cfg.log_format == "json"
        else structlog.dev.ConsoleRenderer()
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            _map_cloud_logging_severity,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _inject_otel_trace_context,
            _make_pii_scrubbing_processor(active_redactor),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=False,
    )
    _CONFIGURED = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structured logger bound with the module component name."""
    if not _CONFIGURED:
        configure_logging()
    return cast(structlog.stdlib.BoundLogger, structlog.get_logger(component=name))
