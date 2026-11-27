"""Guided error schemas that return structured recovery instructions back to the LLM."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ErrorCode(StrEnum):
    """Canonical machine-readable tool and policy error codes."""

    INVALID_ENGAGEMENT_ID = "INVALID_ENGAGEMENT_ID"
    ENGAGEMENT_NOT_FOUND = "ENGAGEMENT_NOT_FOUND"
    MISSING_PREREQUISITE_DATA = "MISSING_PREREQUISITE_DATA"
    AUDIT_REQUIRED_BEFORE_ACTION = "AUDIT_REQUIRED_BEFORE_ACTION"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    HITL_CONFIRMATION_REQUIRED = "HITL_CONFIRMATION_REQUIRED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    MCP_UNAVAILABLE = "MCP_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ToolErrorResponse(BaseModel):
    """Structured error envelope with explicit LLM recovery guidance.

    Rather than raising uncaught exceptions that halt reasoning loops, every
    DeliveryPulse tool returns this validated schema so the LLM understands
    *why* the call failed and *which* corrective tool call to execute next.
    """

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: ErrorCode = Field(..., description="Stable machine-readable error classification.")
    message: str = Field(..., min_length=1, description="Clear human-readable error diagnosis.")
    invalid_input: dict[str, Any] = Field(
        default_factory=dict,
        description="Sanitized echo of the invalid or rejected input fields.",
    )
    recovery_steps: list[str] = Field(
        ...,
        min_length=1,
        description="Ordered, actionable recovery instructions the LLM should follow.",
    )
    suggested_next_tools: list[str] = Field(
        default_factory=list,
        description="Exact tool names recommended to resolve this error.",
    )
    retryable: bool = Field(
        default=True,
        description="Whether retrying with corrected arguments or after prerequisite steps can succeed.",
    )


def build_tool_error(
    *,
    error_code: ErrorCode,
    message: str,
    recovery_steps: list[str],
    suggested_next_tools: list[str] | None = None,
    invalid_input: dict[str, Any] | None = None,
    retryable: bool = True,
) -> dict[str, Any]:
    """Construct and validate a JSON-serializable guided tool error payload."""
    payload = ToolErrorResponse(
        error_code=error_code,
        message=message,
        invalid_input=invalid_input or {},
        recovery_steps=recovery_steps,
        suggested_next_tools=suggested_next_tools or [],
        retryable=retryable,
    )
    return payload.model_dump(mode="json")
