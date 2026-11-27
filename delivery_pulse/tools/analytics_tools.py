"""Deterministic delivery health audit and financial burn forecasting tools."""

from __future__ import annotations

from datetime import date
from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from delivery_pulse.data.synthetic_psa_store import DEFAULT_REFERENCE_DATE, get_psa_store
from delivery_pulse.rules.health_engine import (
    compute_burn_and_margin_forecast,
    evaluate_engagement_health,
)
from delivery_pulse.schemas.domain import HealthEvaluationRequest
from delivery_pulse.schemas.errors import ErrorCode, build_tool_error
from delivery_pulse.tools.psa_tools import _validate_engagement_id_or_error


def _parse_as_of_date(as_of_date: str | None) -> tuple[date | None, dict[str, Any] | None]:
    if not as_of_date:
        return DEFAULT_REFERENCE_DATE, None
    try:
        return date.fromisoformat(as_of_date.strip()), None
    except ValueError:
        return None, build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Invalid as_of_date '{as_of_date}'. Expected ISO format YYYY-MM-DD.",
            invalid_input={"as_of_date": as_of_date},
            recovery_steps=[
                "Pass `as_of_date` formatted as YYYY-MM-DD (e.g., '2026-11-15'), "
                "or omit it to use the default synthetic evaluation date.",
            ],
            suggested_next_tools=["evaluate_engagement_health_rules"],
        )


def evaluate_engagement_health_rules(
    engagement_id: str,
    as_of_date: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Run the deterministic 8-rule Delivery Governance (DG-01..DG-08) health engine.

    Always call this tool before reporting an engagement's RAG status, health
    score, or rule compliance, and ALWAYS before proposing or executing an
    executive escalation or SOW change order. Records the audited result into
    session state so downstream policy guardrails and remediation agents can
    verify groundedness.

    Evaluated rules:
        - ``DG-01``: Approved SOW Baseline Coverage
        - ``DG-02``: Hours Burn vs Schedule Variance (``NOT_APPLICABLE`` if no SOW baseline)
        - ``DG-03``: Projected Gross Margin Health (``NOT_APPLICABLE`` if no SOW baseline)
        - ``DG-04``: Contractual Milestone Schedule Adherence (skips undated milestones safely)
        - ``DG-05``: Unapproved Timecard Backlog
        - ``DG-06``: Consultant Allocation Sustainability
        - ``DG-07``: Executive Sponsor Governance Coverage
        - ``DG-08``: Status Reporting Freshness

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.
        as_of_date: Optional ISO evaluation date (``YYYY-MM-DD``). Defaults to
            ``2026-11-15`` for deterministic synthetic reproducibility.

    Returns:
        Validated ``HealthEvaluationResponse`` JSON dictionary with
        ``computed_rag_status``, ``declared_rag_status``, ``health_score``,
        ``requires_executive_escalation``, and itemized ``rules`` evidence.
    """
    parsed_date, date_err = _parse_as_of_date(as_of_date)
    if date_err is not None or parsed_date is None:
        return date_err  # type: ignore[return-value]

    try:
        req = HealthEvaluationRequest(
            engagement_id=(engagement_id or "").strip().upper(),
            as_of_date=parsed_date,
        )
    except ValidationError:
        _, id_err = _validate_engagement_id_or_error(engagement_id)
        return id_err  # type: ignore[return-value]

    valid_id, lookup_err = _validate_engagement_id_or_error(req.engagement_id)
    if lookup_err is not None or valid_id is None:
        return lookup_err  # type: ignore[return-value]

    store = get_psa_store()
    engagement = store.get_engagement(valid_id)
    assert engagement is not None

    evaluation = evaluate_engagement_health(
        engagement=engagement,
        allocations=store.get_allocations(valid_id),
        timecards=store.get_timecards(valid_id, include_drafts=True),
        milestones=store.get_milestones(valid_id),
        sow_baseline=store.get_sow_baseline(valid_id),
        as_of_date=parsed_date,
    )
    payload = evaluation.model_dump(mode="json")

    if tool_context is not None:
        audited_ids = list(tool_context.state.get("audited_engagements", []))
        if valid_id not in audited_ids:
            audited_ids.append(valid_id)
        tool_context.state["audited_engagements"] = audited_ids
        tool_context.state["active_engagement_id"] = valid_id
        tool_context.state["latest_computed_rag"] = evaluation.computed_rag_status
        tool_context.state[f"audit_result:{valid_id}"] = {
            "computed_rag_status": evaluation.computed_rag_status,
            "declared_rag_status": evaluation.declared_rag_status,
            "health_score": evaluation.health_score,
            "fail_count": evaluation.fail_count,
            "warning_count": evaluation.warning_count,
            "requires_executive_escalation": evaluation.requires_executive_escalation,
        }

    return payload


def compute_margin_and_burn_forecast(
    engagement_id: str,
    as_of_date: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Compute deterministic hours burn, incurred cost, gross margin, and EAC overrun.

    Use this tool alongside ``evaluate_engagement_health_rules`` whenever
    evaluating financial risk, fixed-fee margin erosion, or sizing a potential
    SOW change order. Never compute these financial figures manually in text.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.
        as_of_date: Optional ISO evaluation date (``YYYY-MM-DD``). Defaults to
            ``2026-11-15``.

    Returns:
        Validated ``BurnForecastResponse`` JSON dictionary with
        ``has_sow_baseline``, ``hours_burn_pct``, ``schedule_elapsed_pct``,
        ``burn_vs_schedule_variance_pct``, ``projected_gross_margin_pct``,
        ``estimate_at_completion_usd``, and ``projected_budget_overrun_usd``.
    """
    parsed_date, date_err = _parse_as_of_date(as_of_date)
    if date_err is not None or parsed_date is None:
        return date_err  # type: ignore[return-value]

    valid_id, lookup_err = _validate_engagement_id_or_error(engagement_id)
    if lookup_err is not None or valid_id is None:
        return lookup_err  # type: ignore[return-value]

    store = get_psa_store()
    engagement = store.get_engagement(valid_id)
    assert engagement is not None

    forecast = compute_burn_and_margin_forecast(
        engagement=engagement,
        allocations=store.get_allocations(valid_id),
        timecards=store.get_timecards(valid_id, include_drafts=True),
        sow_baseline=store.get_sow_baseline(valid_id),
        as_of_date=parsed_date,
    )
    payload = forecast.model_dump(mode="json")
    if tool_context is not None:
        tool_context.state[f"burn_forecast:{valid_id}"] = payload
    return payload
