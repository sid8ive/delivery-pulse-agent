"""Unit tests for PSA tools, guided error recovery, and HITL confirmation hooks."""

from __future__ import annotations

from delivery_pulse.tools.analytics_tools import (
    compute_margin_and_burn_forecast,
    evaluate_engagement_health_rules,
)
from delivery_pulse.tools.hitl_actions import (
    approve_remediation_plan,
    request_change_order_approval,
    submit_executive_escalation_alert,
)
from delivery_pulse.tools.psa_tools import (
    fetch_engagement_overview,
    fetch_sow_baseline_estimate,
    list_active_engagements,
    list_engagement_milestones,
    list_engagement_staffing_allocations,
    list_engagement_timecard_entries,
)
from tests.conftest import FakeToolConfirmation, FakeToolContext


def test_list_and_filter_active_engagements() -> None:
    all_res = list_active_engagements()
    assert all_res["status"] == "ok"
    assert all_res["total_count"] == 5

    red_res = list_active_engagements(rag_filter="RED")
    assert red_res["total_count"] == 1
    assert red_res["engagements"][0]["engagement_id"] == "ENG-2026-005"

    bad_filter = list_active_engagements(stage_filter="BOGUS")
    assert bad_filter["status"] == "error"
    assert bad_filter["error_code"] == "VALIDATION_ERROR"
    assert bad_filter["recovery_steps"]


def test_guided_error_recovery_on_invalid_and_unknown_engagement_ids() -> None:
    bad_fmt = fetch_engagement_overview("helios")
    assert bad_fmt["status"] == "error"
    assert bad_fmt["error_code"] == "INVALID_ENGAGEMENT_ID"
    assert "list_active_engagements" in bad_fmt["suggested_next_tools"]
    assert len(bad_fmt["recovery_steps"]) >= 2

    missing = fetch_engagement_overview("ENG-2026-999")
    assert missing["status"] == "error"
    assert missing["error_code"] == "ENGAGEMENT_NOT_FOUND"
    assert "ENG-2026-001" in missing["message"]


def test_psa_tools_populate_session_state_cleanly(fake_tool_context: FakeToolContext) -> None:
    ov = fetch_engagement_overview("ENG-2026-002", tool_context=fake_tool_context)
    assert ov["status"] == "ok"
    assert fake_tool_context.state["active_engagement_id"] == "ENG-2026-002"

    staff = list_engagement_staffing_allocations("ENG-2026-002", tool_context=fake_tool_context)
    assert staff["overallocated_consultants"]

    tc = list_engagement_timecard_entries(
        "ENG-2026-002", max_entries=2, tool_context=fake_tool_context
    )
    assert tc["returned_entry_count"] == 2
    assert tc["total_entry_count"] == 5
    assert tc["unapproved_hours"] > 80.0

    ms = list_engagement_milestones("ENG-2026-003", tool_context=fake_tool_context)
    assert ms["missing_date_count"] == 1

    sow = fetch_sow_baseline_estimate("ENG-2026-003", tool_context=fake_tool_context)
    assert sow["has_sow_baseline"] is False


def test_hitl_escalation_enforces_audit_first_then_human_confirmation() -> None:
    ctx = FakeToolContext()

    # 1. Blocked before deterministic audit runs
    blocked = submit_executive_escalation_alert(
        engagement_id="ENG-2026-002",
        severity="CRITICAL",
        recipient_group="executive_steering_committee",
        executive_summary="Helios engagement is projected to overrun budget and has overdue milestones.",
        recommended_actions=["Convene steering recovery war-room within 48 hours."],
        tool_context=ctx,
    )
    assert blocked["status"] == "error"
    assert blocked["error_code"] == "AUDIT_REQUIRED_BEFORE_ACTION"

    # 2. Run audit -> now HITL pause gate triggers and calls request_confirmation
    audit = evaluate_engagement_health_rules("ENG-2026-002", tool_context=ctx)
    assert audit["computed_rag_status"] == "RED"

    paused = submit_executive_escalation_alert(
        engagement_id="ENG-2026-002",
        severity="CRITICAL",
        recipient_group="executive_steering_committee",
        executive_summary="Helios engagement is RED with 5 rule failures and projected budget overrun.",
        recommended_actions=["Convene steering recovery war-room within 48 hours."],
        tool_context=ctx,
    )
    assert paused["status"] == "pending_human_confirmation"
    assert len(ctx.confirmation_requests) == 1

    # 3. Provide explicit human confirmation -> action executes
    ctx.tool_confirmation = FakeToolConfirmation(confirmed=True)
    dispatched = submit_executive_escalation_alert(
        engagement_id="ENG-2026-002",
        severity="CRITICAL",
        recipient_group="executive_steering_committee",
        executive_summary="Helios engagement is RED with 5 rule failures and projected budget overrun.",
        recommended_actions=["Convene steering recovery war-room within 48 hours."],
        tool_context=ctx,
    )
    assert dispatched["status"] == "dispatched"
    assert dispatched["human_confirmed"] is True
    assert dispatched["escalation_ticket_id"].startswith("ESC-002-")


def test_hitl_change_order_pauses_then_submits_when_confirmed() -> None:
    ctx = FakeToolContext()
    evaluate_engagement_health_rules("ENG-2026-005", tool_context=ctx)
    forecast = compute_margin_and_burn_forecast("ENG-2026-005", tool_context=ctx)
    assert forecast["projected_budget_overrun_usd"] > 0

    paused = request_change_order_approval(
        engagement_id="ENG-2026-005",
        requested_budget_delta_usd=185_000.0,
        requested_additional_hours=700.0,
        business_justification="Scope expansion for regulatory latency benchmarks drove burn overrun.",
        proposed_new_end_date="2027-02-15",
        tool_context=ctx,
    )
    assert paused["status"] == "pending_human_confirmation"
    assert len(ctx.confirmation_requests) == 1

    ctx.tool_confirmation = FakeToolConfirmation(confirmed=True)
    submitted = request_change_order_approval(
        engagement_id="ENG-2026-005",
        requested_budget_delta_usd=185_000.0,
        requested_additional_hours=700.0,
        business_justification="Scope expansion for regulatory latency benchmarks drove burn overrun.",
        proposed_new_end_date="2027-02-15",
        tool_context=ctx,
    )
    assert submitted["status"] == "submitted_for_finance_signoff"
    assert submitted["human_confirmed"] is True


def test_approve_remediation_plan_enforces_quality_threshold_and_escalates_loop() -> None:
    ctx = FakeToolContext()
    rejected = approve_remediation_plan(0.72, "Still missing owner roles.", tool_context=ctx)
    assert rejected["status"] == "error"
    assert ctx.actions.escalate is False

    approved = approve_remediation_plan(
        0.92,
        "Grounded in DG-01..DG-08 evidence with clear P0/P1 owners.",
        tool_context=ctx,
    )
    assert approved["approved"] is True
    assert ctx.actions.escalate is True
    assert ctx.state["remediation_plan_approved"] is True
