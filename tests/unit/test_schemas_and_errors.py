"""Unit tests for strict Pydantic JSON schemas and guided ToolErrorResponse payloads."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from delivery_pulse.schemas.domain import (
    ChangeOrderRequest,
    EngagementLookupRequest,
    ExecutiveEscalationRequest,
    TimecardQueryRequest,
)
from delivery_pulse.schemas.errors import ErrorCode, ToolErrorResponse, build_tool_error


def test_engagement_lookup_schema_enforces_strict_pattern() -> None:
    valid = EngagementLookupRequest(engagement_id="ENG-2026-001")
    assert valid.engagement_id == "ENG-2026-001"

    with pytest.raises(ValidationError):
        EngagementLookupRequest(engagement_id="invalid-id")

    with pytest.raises(ValidationError):
        EngagementLookupRequest(engagement_id="ENG-2026-001", unexpected_field="x")  # type: ignore[call-arg]


def test_timecard_query_bounds_max_entries() -> None:
    req = TimecardQueryRequest(engagement_id="ENG-2026-002", max_entries=25)
    assert req.max_entries == 25

    with pytest.raises(ValidationError):
        TimecardQueryRequest(engagement_id="ENG-2026-002", max_entries=500)


def test_high_stakes_request_schemas_reject_invalid_values() -> None:
    with pytest.raises(ValidationError):
        ExecutiveEscalationRequest(
            engagement_id="ENG-2026-002",
            severity="LOW",  # type: ignore[arg-type]
            recipient_group="executive_steering_committee",
            executive_summary="Too short",
            recommended_actions=[],
        )

    with pytest.raises(ValidationError):
        ChangeOrderRequest(
            engagement_id="ENG-2026-002",
            requested_budget_delta_usd=-100.0,
            requested_additional_hours=50.0,
            business_justification="Valid justification with enough detail to pass length check.",
        )


def test_build_tool_error_emits_validated_recovery_envelope() -> None:
    payload = build_tool_error(
        error_code=ErrorCode.INVALID_ENGAGEMENT_ID,
        message="Bad ID format",
        invalid_input={"engagement_id": "abc"},
        recovery_steps=["Call list_active_engagements first."],
        suggested_next_tools=["list_active_engagements"],
    )
    validated = ToolErrorResponse.model_validate(payload)
    assert validated.status == "error"
    assert validated.error_code == ErrorCode.INVALID_ENGAGEMENT_ID
    assert validated.suggested_next_tools == ["list_active_engagements"]
    assert validated.recovery_steps
