"""Structured output schemas for multi-agent workflow synthesis, critique, and HITL actions."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from delivery_pulse.schemas.domain import ENGAGEMENT_ID_PATTERN, HealthRagStatus


class HealthAuditReport(BaseModel):
    """Structured audit synthesis produced by the Health Rules Auditor sub-agent."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    computed_rag_status: HealthRagStatus
    health_score: int = Field(..., ge=0, le=100)
    executive_headline: str = Field(..., min_length=10, max_length=300)
    critical_findings: list[str] = Field(default_factory=list)
    warning_findings: list[str] = Field(default_factory=list)
    not_applicable_checks: list[str] = Field(default_factory=list)
    key_financial_metrics: dict[str, float | str | None] = Field(default_factory=dict)
    escalation_recommended: bool = False


class RemediationActionItem(BaseModel):
    """A single concrete recovery action in a remediation plan."""

    model_config = ConfigDict(extra="forbid")

    priority: Literal["P0", "P1", "P2"]
    owner_role: str
    action: str = Field(..., min_length=10)
    target_timeframe: str
    expected_impact: str
    requires_human_approval: bool = False


class RemediationPlan(BaseModel):
    """Prioritized remediation plan drafted by the Reasoning/Pro Remediation Strategist."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    overall_strategy: str = Field(..., min_length=20)
    actions: list[RemediationActionItem] = Field(..., min_length=1, max_length=10)
    proposed_escalation_needed: bool = False
    proposed_change_order_needed: bool = False
    estimated_margin_recovery_pct: float | None = Field(default=None, ge=-100.0, le=100.0)


class CriticReviewVerdict(BaseModel):
    """Self-evaluation verdict emitted by the Governance Critic in the LoopAgent."""

    model_config = ConfigDict(extra="forbid")

    approved: bool
    quality_score: float = Field(..., ge=0.0, le=1.0)
    grounded_in_evidence: bool
    policy_compliant: bool
    critique_notes: list[str] = Field(default_factory=list)
    revision_instructions: str = ""


class HITLConfirmationPayload(BaseModel):
    """Explicit human-in-the-loop pause payload returned before mutating actions execute."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending_human_confirmation"] = "pending_human_confirmation"
    action_type: Literal["executive_escalation_alert", "change_order_approval"]
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    confirmation_prompt: str
    impact_summary: dict[str, Any]
    how_to_approve: str


class ExecutiveEscalationResponse(BaseModel):
    """Validated response after human-confirmed executive escalation dispatch."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["dispatched"] = "dispatched"
    escalation_ticket_id: str
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    severity: Literal["HIGH", "CRITICAL"]
    recipient_group: str
    human_confirmed: Literal[True] = True
    audit_note: str


class ChangeOrderResponse(BaseModel):
    """Validated response after human-confirmed change order submission."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["submitted_for_finance_signoff"] = "submitted_for_finance_signoff"
    change_order_id: str
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    requested_budget_delta_usd: float
    requested_additional_hours: float
    human_confirmed: Literal[True] = True
    audit_note: str
