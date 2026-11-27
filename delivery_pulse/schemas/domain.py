"""Strict Pydantic v2 domain and tool input/output schemas for synthetic PSA data."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ENGAGEMENT_ID_PATTERN = r"^ENG-\d{4}-\d{3}$"

BillingModel = Literal["TIME_AND_MATERIALS", "FIXED_FEE", "HYBRID"]
EngagementStage = Literal["INITIATION", "IN_DELIVERY", "AT_RISK", "CLOSING", "CLOSED"]
HealthRagStatus = Literal["GREEN", "YELLOW", "RED"]
RuleStatus = Literal["PASS", "WARNING", "FAIL", "NOT_APPLICABLE"]
RuleSeverity = Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
TimecardStatus = Literal["APPROVED", "SUBMITTED", "DRAFT", "REJECTED"]
MilestoneStatus = Literal["COMPLETED", "IN_PROGRESS", "AT_RISK", "OVERDUE", "NOT_STARTED"]


# ---------------------------------------------------------------------------
# Tool Input Validation Schemas
# ---------------------------------------------------------------------------


class EngagementLookupRequest(BaseModel):
    """Strict input schema for engagement-scoped lookup tools."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(
        ...,
        pattern=ENGAGEMENT_ID_PATTERN,
        description="Synthetic engagement identifier in ENG-YYYY-NNN format (e.g., ENG-2026-001).",
    )


class TimecardQueryRequest(BaseModel):
    """Strict input schema for querying engagement timecards."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(
        ...,
        pattern=ENGAGEMENT_ID_PATTERN,
        description="Synthetic engagement identifier in ENG-YYYY-NNN format.",
    )
    include_drafts: bool = Field(
        default=True,
        description="Whether to include unapproved draft/submitted timecards in the summary.",
    )
    max_entries: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum number of individual timecard entries returned to avoid context bloat.",
    )


class HealthEvaluationRequest(BaseModel):
    """Strict input schema for deterministic engagement health rule evaluation."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(
        ...,
        pattern=ENGAGEMENT_ID_PATTERN,
        description="Synthetic engagement identifier in ENG-YYYY-NNN format.",
    )
    as_of_date: date | None = Field(
        default=None,
        description="Optional ISO reference date (YYYY-MM-DD) for deterministic rule evaluation.",
    )


class ExecutiveEscalationRequest(BaseModel):
    """Strict input schema for high-stakes executive escalation alerts."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    severity: Literal["HIGH", "CRITICAL"] = Field(
        ...,
        description="Escalation severity level. Only HIGH or CRITICAL issues warrant steering alerts.",
    )
    recipient_group: Literal[
        "regional_delivery_vp",
        "executive_steering_committee",
        "practice_finance_council",
    ] = Field(..., description="Target governance escalation channel.")
    executive_summary: str = Field(
        ...,
        min_length=20,
        max_length=1500,
        description="Concise factual summary grounded in audited metrics.",
    )
    recommended_actions: list[str] = Field(
        ...,
        min_length=1,
        max_length=8,
        description="Concrete remediation actions requiring executive sponsorship.",
    )


class ChangeOrderRequest(BaseModel):
    """Strict input schema for high-stakes SOW change order approval requests."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    requested_budget_delta_usd: float = Field(
        ...,
        gt=0.0,
        le=5_000_000.0,
        description="Additional SOW funding requested in USD.",
    )
    requested_additional_hours: float = Field(
        ...,
        gt=0.0,
        le=25_000.0,
        description="Additional planned consulting hours covered by this change order.",
    )
    business_justification: str = Field(
        ...,
        min_length=20,
        max_length=1500,
        description="Audited rationale tying scope/burn variance to the change order.",
    )
    proposed_new_end_date: date | None = Field(
        default=None,
        description="Optional revised target completion date (YYYY-MM-DD).",
    )


class GovernanceNoteRequest(BaseModel):
    """Strict input schema for persisting cross-session governance notes."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    category: Literal["decision", "risk_acceptance", "stakeholder_preference", "remediation_note"]
    note_text: str = Field(..., min_length=10, max_length=2000)


class MemoryRecallRequest(BaseModel):
    """Strict input schema for semantic long-term memory recall."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=3, max_length=500)
    top_k: int = Field(default=5, ge=1, le=20)


# ---------------------------------------------------------------------------
# Domain Entity Schemas (Synthetic PSA Data Model)
# ---------------------------------------------------------------------------


class EngagementOverview(BaseModel):
    """Core metadata for a synthetic consulting engagement."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    engagement_name: str
    client_account: str
    practice_area: str
    region: str
    billing_model: BillingModel
    stage: EngagementStage
    delivery_manager: str
    executive_sponsor: str | None = None
    start_date: date
    planned_end_date: date
    last_status_update_date: date
    sow_estimate_id: str | None = Field(
        default=None,
        description="Approved SOW baseline estimate ID. None indicates no approved SOW baseline exists.",
    )
    contracted_value_usd: float = Field(..., ge=0.0)
    target_gross_margin_pct: float = Field(..., ge=0.0, le=100.0)
    declared_rag_status: HealthRagStatus


class EngagementSummaryItem(BaseModel):
    """Lightweight catalog entry for discovering valid engagement IDs."""

    model_config = ConfigDict(extra="forbid")

    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    engagement_name: str
    client_account: str
    stage: EngagementStage
    declared_rag_status: HealthRagStatus
    billing_model: BillingModel


class StaffingAllocation(BaseModel):
    """Consultant staffing assignment for an engagement."""

    model_config = ConfigDict(extra="forbid")

    allocation_id: str
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    consultant_id: str
    consultant_name: str
    role: str
    allocation_pct: float = Field(..., ge=0.0, le=200.0)
    planned_hours: float = Field(..., ge=0.0)
    bill_rate_usd: float = Field(..., ge=0.0)
    cost_rate_usd: float = Field(..., ge=0.0)
    start_date: date
    end_date: date


class TimecardEntry(BaseModel):
    """Billing-period roll-up or weekly timecard entry logged against an engagement."""

    model_config = ConfigDict(extra="forbid")

    timecard_id: str
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    consultant_id: str
    consultant_name: str
    week_ending: date
    billable_hours: float = Field(
        ...,
        ge=0.0,
        le=2500.0,
        description="Billable hours recorded for the weekly or period roll-up timecard.",
    )
    non_billable_hours: float = Field(
        ...,
        ge=0.0,
        le=2500.0,
        description="Non-billable hours recorded for the weekly or period roll-up timecard.",
    )
    status: TimecardStatus
    workstream: str


class MilestoneRecord(BaseModel):
    """Contractual or internal delivery milestone."""

    model_config = ConfigDict(extra="forbid")

    milestone_id: str
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    title: str
    planned_date: date | None = None
    actual_date: date | None = None
    status: MilestoneStatus
    billable_amount_usd: float = Field(default=0.0, ge=0.0)
    owner: str


class SowBaselineEstimate(BaseModel):
    """Approved Statement of Work (SOW) baseline hours, budget, and cost structure."""

    model_config = ConfigDict(extra="forbid")

    estimate_id: str
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    version: str
    approved_date: date
    baseline_hours: float = Field(..., gt=0.0)
    baseline_budget_usd: float = Field(..., gt=0.0)
    baseline_cost_usd: float = Field(..., ge=0.0)
    contingency_reserve_usd: float = Field(default=0.0, ge=0.0)
    approved_change_orders_usd: float = Field(default=0.0, ge=0.0)


# ---------------------------------------------------------------------------
# Tool Output Response Schemas
# ---------------------------------------------------------------------------


class EngagementListResponse(BaseModel):
    """Validated response for listing active synthetic engagements."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    total_count: int = Field(..., ge=0)
    engagements: list[EngagementSummaryItem]


class StaffingSummaryResponse(BaseModel):
    """Validated response for engagement staffing allocations."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    total_consultants: int = Field(..., ge=0)
    total_planned_hours: float = Field(..., ge=0.0)
    overallocated_consultants: list[str]
    allocations: list[StaffingAllocation]


class TimecardSummaryResponse(BaseModel):
    """Validated response for engagement timecard totals and recent entries."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    total_billable_hours: float = Field(..., ge=0.0)
    total_non_billable_hours: float = Field(..., ge=0.0)
    approved_hours: float = Field(..., ge=0.0)
    unapproved_hours: float = Field(..., ge=0.0)
    unapproved_entry_count: int = Field(..., ge=0)
    returned_entry_count: int = Field(..., ge=0)
    total_entry_count: int = Field(..., ge=0)
    entries: list[TimecardEntry]


class MilestoneSummaryResponse(BaseModel):
    """Validated response for engagement milestones."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    total_milestones: int = Field(..., ge=0)
    completed_count: int = Field(..., ge=0)
    overdue_count: int = Field(..., ge=0)
    missing_date_count: int = Field(..., ge=0)
    milestones: list[MilestoneRecord]


class SowBaselineResponse(BaseModel):
    """Validated response for SOW baseline estimate lookup."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    has_sow_baseline: bool
    baseline: SowBaselineEstimate | None = None
    note: str = ""


class RuleEvaluationResult(BaseModel):
    """Outcome of a single deterministic engagement governance rule."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str = Field(..., pattern=r"^DG-\d{2}$")
    rule_name: str
    status: RuleStatus
    severity: RuleSeverity
    evidence: str
    metric_value: float | None = None
    threshold_value: float | None = None
    recommendation: str


class HealthEvaluationResponse(BaseModel):
    """Complete deterministic governance audit output for an engagement."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    engagement_name: str
    as_of_date: date
    computed_rag_status: HealthRagStatus
    declared_rag_status: HealthRagStatus
    health_score: int = Field(..., ge=0, le=100)
    pass_count: int = Field(..., ge=0)
    warning_count: int = Field(..., ge=0)
    fail_count: int = Field(..., ge=0)
    not_applicable_count: int = Field(..., ge=0)
    requires_executive_escalation: bool
    rules: list[RuleEvaluationResult]

    @field_validator("health_score")
    @classmethod
    def _validate_score_bounds(cls, value: int) -> int:
        return max(0, min(100, value))


class BurnForecastResponse(BaseModel):
    """Deterministic budget burn, gross margin, and estimate-at-completion forecast."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    engagement_id: str = Field(..., pattern=ENGAGEMENT_ID_PATTERN)
    has_sow_baseline: bool
    total_logged_hours: float = Field(..., ge=0.0)
    baseline_hours: float | None = None
    hours_burn_pct: float | None = None
    schedule_elapsed_pct: float = Field(..., ge=0.0, le=200.0)
    burn_vs_schedule_variance_pct: float | None = None
    incurred_cost_usd: float = Field(..., ge=0.0)
    recognized_revenue_usd: float = Field(..., ge=0.0)
    projected_gross_margin_pct: float | None = None
    target_gross_margin_pct: float
    estimate_at_completion_usd: float | None = None
    projected_budget_overrun_usd: float | None = None
    forecast_note: str = ""
