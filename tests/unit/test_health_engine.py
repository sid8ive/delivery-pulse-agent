"""Unit tests for the deterministic Delivery Governance Health Engine (DG-01..DG-08)."""

from __future__ import annotations

from delivery_pulse.data.synthetic_psa_store import DEFAULT_REFERENCE_DATE, get_psa_store
from delivery_pulse.rules.health_engine import (
    compute_burn_and_margin_forecast,
    evaluate_engagement_health,
)


def _eval_by_id(engagement_id: str):
    store = get_psa_store()
    eng = store.get_engagement(engagement_id)
    assert eng is not None
    return evaluate_engagement_health(
        engagement=eng,
        allocations=store.get_allocations(engagement_id),
        timecards=store.get_timecards(engagement_id),
        milestones=store.get_milestones(engagement_id),
        sow_baseline=store.get_sow_baseline(engagement_id),
        as_of_date=DEFAULT_REFERENCE_DATE,
    )


def test_healthy_engagement_scores_green_with_zero_failures() -> None:
    result = _eval_by_id("ENG-2026-001")
    assert result.computed_rag_status == "GREEN"
    assert result.fail_count == 0
    assert result.warning_count == 0
    assert result.requires_executive_escalation is False
    assert result.health_score == 100


def test_critical_engagement_flags_rag_mismatch_and_escalation() -> None:
    result = _eval_by_id("ENG-2026-002")
    assert result.declared_rag_status == "YELLOW"
    assert result.computed_rag_status == "RED"
    assert result.requires_executive_escalation is True
    rule_map = {r.rule_id: r.status for r in result.rules}
    assert rule_map["DG-02"] == "FAIL"
    assert rule_map["DG-03"] == "FAIL"
    assert rule_map["DG-04"] == "FAIL"
    assert rule_map["DG-05"] == "FAIL"
    assert rule_map["DG-06"] == "FAIL"


def test_missing_sow_baseline_and_undated_milestone_are_gracefully_not_applicable() -> None:
    result = _eval_by_id("ENG-2026-003")
    rule_map = {r.rule_id: r.status for r in result.rules}
    assert rule_map["DG-01"] == "WARNING"
    assert rule_map["DG-02"] == "NOT_APPLICABLE"
    assert rule_map["DG-03"] == "NOT_APPLICABLE"
    assert rule_map["DG-04"] == "PASS"
    assert result.not_applicable_count == 2

    store = get_psa_store()
    eng = store.get_engagement("ENG-2026-003")
    assert eng is not None
    forecast = compute_burn_and_margin_forecast(
        engagement=eng,
        allocations=store.get_allocations("ENG-2026-003"),
        timecards=store.get_timecards("ENG-2026-003"),
        sow_baseline=None,
    )
    assert forecast.has_sow_baseline is False
    assert forecast.hours_burn_pct is None
    assert forecast.projected_gross_margin_pct is None


def test_missing_sponsor_triggers_dg07_failure_on_high_value_engagement() -> None:
    result = _eval_by_id("ENG-2026-005")
    rule_map = {r.rule_id: r.status for r in result.rules}
    assert rule_map["DG-07"] == "FAIL"
    assert rule_map["DG-08"] == "FAIL"
    assert result.computed_rag_status == "RED"
