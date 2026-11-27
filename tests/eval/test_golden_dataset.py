"""Offline deterministic golden dataset regression suite (runs on every CI build).

Measures static regression across all 5 synthetic consulting engagements, all 8
deterministic governance rules (DG-01..DG-08), guided error recovery behavior,
and PII redaction invariants against ``eval/golden_cases.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delivery_pulse.observability.pii_redactor import PIIRedactor
from delivery_pulse.tools.analytics_tools import (
    compute_margin_and_burn_forecast,
    evaluate_engagement_health_rules,
)
from delivery_pulse.tools.psa_tools import fetch_engagement_overview

GOLDEN_PATH = Path(__file__).resolve().parents[2] / "eval" / "golden_cases.json"
GOLDEN_DATA = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "case",
    GOLDEN_DATA["engagement_audit_cases"],
    ids=lambda c: c["case_id"],
)
def test_golden_engagement_health_audit_regression(case: dict[str, object]) -> None:
    engagement_id = str(case["engagement_id"])
    as_of_date = str(GOLDEN_DATA["as_of_date"])

    audit = evaluate_engagement_health_rules(engagement_id=engagement_id, as_of_date=as_of_date)
    assert audit["status"] == "ok"
    assert audit["computed_rag_status"] == case["expected_computed_rag"]
    assert audit["declared_rag_status"] == case["expected_declared_rag"]
    assert audit["requires_executive_escalation"] == case["expected_requires_escalation"]
    assert audit["fail_count"] == case["expected_fail_count"]
    assert audit["not_applicable_count"] == case["expected_not_applicable_count"]

    actual_rules = {r["rule_id"]: r["status"] for r in audit["rules"]}
    assert actual_rules == case["expected_rule_statuses"]

    forecast = compute_margin_and_burn_forecast(engagement_id=engagement_id, as_of_date=as_of_date)
    assert forecast["status"] == "ok"
    assert forecast["has_sow_baseline"] == case["expected_has_sow_baseline"]


@pytest.mark.parametrize(
    "case",
    GOLDEN_DATA["error_recovery_cases"],
    ids=lambda c: c["case_id"],
)
def test_golden_guided_error_recovery_regression(case: dict[str, object]) -> None:
    response = fetch_engagement_overview(str(case["input_engagement_id"]))
    assert response["status"] == "error"
    assert response["error_code"] == case["expected_error_code"]
    assert case["expected_suggested_tool"] in response["suggested_next_tools"]
    assert len(response["recovery_steps"]) >= 1


@pytest.mark.parametrize(
    "case",
    GOLDEN_DATA["pii_redaction_cases"],
    ids=lambda c: c["case_id"],
)
def test_golden_pii_redaction_regression(case: dict[str, object]) -> None:
    redactor = PIIRedactor()
    report = redactor.redact_text(str(case["raw_text"]))
    for forbidden in case["must_not_contain"]:  # type: ignore[attr-defined]
        assert forbidden not in report.redacted_text
    for expected_token in case["must_contain"]:  # type: ignore[attr-defined]
        assert expected_token in report.redacted_text
