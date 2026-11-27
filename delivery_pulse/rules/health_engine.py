"""Deterministic Engagement Health & Financial Burn Rules Engine.

Separates deterministic math and compliance rule checks from LLM synthesis so
every financial metric, RAG status, and rule violation is reproducible, testable,
and auditable without hallucination risk.
"""

from __future__ import annotations

from datetime import date

from delivery_pulse.data.synthetic_psa_store import DEFAULT_REFERENCE_DATE
from delivery_pulse.schemas.domain import (
    BurnForecastResponse,
    EngagementOverview,
    HealthEvaluationResponse,
    HealthRagStatus,
    MilestoneRecord,
    RuleEvaluationResult,
    SowBaselineEstimate,
    StaffingAllocation,
    TimecardEntry,
)


def _compute_schedule_elapsed_pct(
    start_date: date,
    planned_end_date: date,
    as_of_date: date,
) -> float:
    total_days = max(1, (planned_end_date - start_date).days)
    elapsed_days = max(0, (as_of_date - start_date).days)
    return round(min(200.0, (elapsed_days / total_days) * 100.0), 1)


def compute_burn_and_margin_forecast(
    *,
    engagement: EngagementOverview,
    allocations: list[StaffingAllocation],
    timecards: list[TimecardEntry],
    sow_baseline: SowBaselineEstimate | None,
    as_of_date: date = DEFAULT_REFERENCE_DATE,
) -> BurnForecastResponse:
    """Compute deterministic hours burn, gross margin, and estimate-at-completion (EAC)."""
    rate_by_consultant = {
        alloc.consultant_id: (alloc.bill_rate_usd, alloc.cost_rate_usd) for alloc in allocations
    }
    default_bill_rate = (
        sum(a.bill_rate_usd for a in allocations) / len(allocations) if allocations else 225.0
    )
    default_cost_rate = (
        sum(a.cost_rate_usd for a in allocations) / len(allocations) if allocations else 145.0
    )

    total_logged_hours = 0.0
    incurred_cost = 0.0
    tm_recognized_revenue = 0.0

    for tc in timecards:
        bill_rate, cost_rate = rate_by_consultant.get(
            tc.consultant_id,
            (default_bill_rate, default_cost_rate),
        )
        entry_total_hours = tc.billable_hours + tc.non_billable_hours
        total_logged_hours += entry_total_hours
        incurred_cost += entry_total_hours * cost_rate
        tm_recognized_revenue += tc.billable_hours * bill_rate

    schedule_elapsed_pct = _compute_schedule_elapsed_pct(
        engagement.start_date,
        engagement.planned_end_date,
        as_of_date,
    )

    if sow_baseline is None:
        return BurnForecastResponse(
            engagement_id=engagement.engagement_id,
            has_sow_baseline=False,
            total_logged_hours=round(total_logged_hours, 1),
            baseline_hours=None,
            hours_burn_pct=None,
            schedule_elapsed_pct=schedule_elapsed_pct,
            burn_vs_schedule_variance_pct=None,
            incurred_cost_usd=round(incurred_cost, 2),
            recognized_revenue_usd=round(tm_recognized_revenue, 2),
            projected_gross_margin_pct=None,
            target_gross_margin_pct=engagement.target_gross_margin_pct,
            estimate_at_completion_usd=None,
            projected_budget_overrun_usd=None,
            forecast_note=(
                "No approved SOW baseline exists for this engagement; burn variance, "
                "EAC, and baseline margin variance are marked NOT_APPLICABLE."
            ),
        )

    total_budget = sow_baseline.baseline_budget_usd + sow_baseline.approved_change_orders_usd
    hours_burn_pct = round((total_logged_hours / sow_baseline.baseline_hours) * 100.0, 1)
    burn_vs_schedule_variance = round(hours_burn_pct - schedule_elapsed_pct, 1)

    if engagement.billing_model == "FIXED_FEE":
        progress_fraction = min(1.0, schedule_elapsed_pct / 100.0)
        recognized_revenue = total_budget * progress_fraction
        eac_cost = (
            incurred_cost / max(0.15, progress_fraction)
            if incurred_cost > 0
            else sow_baseline.baseline_cost_usd
        )
        projected_margin_pct = round(((total_budget - eac_cost) / total_budget) * 100.0, 1)
        eac_billable_equivalent = round(
            total_budget * (hours_burn_pct / max(15.0, schedule_elapsed_pct)),
            2,
        )
    else:
        recognized_revenue = tm_recognized_revenue
        projected_margin_pct = (
            round(((recognized_revenue - incurred_cost) / recognized_revenue) * 100.0, 1)
            if recognized_revenue > 0
            else 0.0
        )
        eac_billable_equivalent = round(
            recognized_revenue / max(0.15, min(1.0, schedule_elapsed_pct / 100.0)),
            2,
        )

    projected_overrun = round(max(0.0, eac_billable_equivalent - total_budget), 2)

    return BurnForecastResponse(
        engagement_id=engagement.engagement_id,
        has_sow_baseline=True,
        total_logged_hours=round(total_logged_hours, 1),
        baseline_hours=sow_baseline.baseline_hours,
        hours_burn_pct=hours_burn_pct,
        schedule_elapsed_pct=schedule_elapsed_pct,
        burn_vs_schedule_variance_pct=burn_vs_schedule_variance,
        incurred_cost_usd=round(incurred_cost, 2),
        recognized_revenue_usd=round(recognized_revenue, 2),
        projected_gross_margin_pct=projected_margin_pct,
        target_gross_margin_pct=engagement.target_gross_margin_pct,
        estimate_at_completion_usd=eac_billable_equivalent,
        projected_budget_overrun_usd=projected_overrun,
        forecast_note=(
            f"Forecast evaluated as of {as_of_date.isoformat()} under "
            f"{engagement.billing_model} billing against SOW baseline {sow_baseline.estimate_id}."
        ),
    )


def evaluate_engagement_health(
    *,
    engagement: EngagementOverview,
    allocations: list[StaffingAllocation],
    timecards: list[TimecardEntry],
    milestones: list[MilestoneRecord],
    sow_baseline: SowBaselineEstimate | None,
    as_of_date: date = DEFAULT_REFERENCE_DATE,
) -> HealthEvaluationResponse:
    """Run all 8 deterministic Delivery Governance (DG-01..DG-08) health checks."""
    forecast = compute_burn_and_margin_forecast(
        engagement=engagement,
        allocations=allocations,
        timecards=timecards,
        sow_baseline=sow_baseline,
        as_of_date=as_of_date,
    )
    rules: list[RuleEvaluationResult] = []

    # DG-01: Approved SOW Baseline Coverage
    if sow_baseline is not None:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-01",
                rule_name="Approved SOW Baseline Coverage",
                status="PASS",
                severity="INFO",
                evidence=(
                    f"Approved SOW baseline {sow_baseline.estimate_id} ({sow_baseline.version}) "
                    f"covers {sow_baseline.baseline_hours:.0f} hrs / "
                    f"${sow_baseline.baseline_budget_usd:,.0f}."
                ),
                metric_value=sow_baseline.baseline_budget_usd,
                threshold_value=1.0,
                recommendation="Maintain SOW baseline alignment with scope changes.",
            )
        )
    else:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-01",
                rule_name="Approved SOW Baseline Coverage",
                status="WARNING",
                severity="MEDIUM",
                evidence=(
                    "No approved SOW baseline estimate is linked to this engagement. "
                    "Financial variance checks (DG-02, DG-03) are skipped as NOT_APPLICABLE."
                ),
                metric_value=0.0,
                threshold_value=1.0,
                recommendation=(
                    "Publish an approved SOW baseline before transitioning out of INITIATION stage."
                ),
            )
        )

    # DG-02: Hours Burn vs Schedule Elapsed Variance
    if not forecast.has_sow_baseline or forecast.burn_vs_schedule_variance_pct is None:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-02",
                rule_name="Hours Burn vs Schedule Variance",
                status="NOT_APPLICABLE",
                severity="INFO",
                evidence="Skipped cleanly because no SOW baseline estimate exists.",
                metric_value=None,
                threshold_value=10.0,
                recommendation="Establish an SOW baseline to activate automated burn tracking.",
            )
        )
    else:
        variance = forecast.burn_vs_schedule_variance_pct
        if variance > 20.0:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-02",
                    rule_name="Hours Burn vs Schedule Variance",
                    status="FAIL",
                    severity="CRITICAL",
                    evidence=(
                        f"Hours burn is {forecast.hours_burn_pct:.1f}% vs "
                        f"{forecast.schedule_elapsed_pct:.1f}% schedule elapsed "
                        f"(+{variance:.1f} pts variance; projected overrun "
                        f"${forecast.projected_budget_overrun_usd or 0:,.0f})."
                    ),
                    metric_value=variance,
                    threshold_value=20.0,
                    recommendation=(
                        "Freeze non-critical scope, review burn rate weekly, and prepare "
                        "a formal SOW change order if scope expanded."
                    ),
                )
            )
        elif variance > 10.0:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-02",
                    rule_name="Hours Burn vs Schedule Variance",
                    status="WARNING",
                    severity="HIGH",
                    evidence=(
                        f"Hours burn ({forecast.hours_burn_pct:.1f}%) leads schedule elapsed "
                        f"({forecast.schedule_elapsed_pct:.1f}%) by +{variance:.1f} pts."
                    ),
                    metric_value=variance,
                    threshold_value=10.0,
                    recommendation="Audit workstream velocity and confirm staffing ramp-down plan.",
                )
            )
        else:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-02",
                    rule_name="Hours Burn vs Schedule Variance",
                    status="PASS",
                    severity="INFO",
                    evidence=(
                        f"Hours burn ({forecast.hours_burn_pct:.1f}%) tracks within tolerance of "
                        f"schedule elapsed ({forecast.schedule_elapsed_pct:.1f}%, variance {variance:+.1f} pts)."
                    ),
                    metric_value=variance,
                    threshold_value=10.0,
                    recommendation="Continue current burn monitoring cadence.",
                )
            )

    # DG-03: Projected Gross Margin Health
    if not forecast.has_sow_baseline or forecast.projected_gross_margin_pct is None:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-03",
                rule_name="Projected Gross Margin Health",
                status="NOT_APPLICABLE",
                severity="INFO",
                evidence="Skipped cleanly because no SOW baseline estimate exists.",
                metric_value=None,
                threshold_value=engagement.target_gross_margin_pct,
                recommendation="Attach an approved SOW baseline to enable margin governance.",
            )
        )
    else:
        margin_gap = round(
            engagement.target_gross_margin_pct - forecast.projected_gross_margin_pct,
            1,
        )
        if margin_gap >= 12.0:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-03",
                    rule_name="Projected Gross Margin Health",
                    status="FAIL",
                    severity="CRITICAL",
                    evidence=(
                        f"Projected gross margin is {forecast.projected_gross_margin_pct:.1f}% "
                        f"against a {engagement.target_gross_margin_pct:.1f}% target "
                        f"(-{margin_gap:.1f} pts erosion)."
                    ),
                    metric_value=forecast.projected_gross_margin_pct,
                    threshold_value=engagement.target_gross_margin_pct - 12.0,
                    recommendation=(
                        "Escalate to Practice Finance Council, rebalance senior/delivery mix, "
                        "and evaluate a commercial change order."
                    ),
                )
            )
        elif margin_gap >= 5.0:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-03",
                    rule_name="Projected Gross Margin Health",
                    status="WARNING",
                    severity="HIGH",
                    evidence=(
                        f"Projected gross margin ({forecast.projected_gross_margin_pct:.1f}%) "
                        f"trails target ({engagement.target_gross_margin_pct:.1f}%) by {margin_gap:.1f} pts."
                    ),
                    metric_value=forecast.projected_gross_margin_pct,
                    threshold_value=engagement.target_gross_margin_pct - 5.0,
                    recommendation="Review non-billable effort and role blending ratios.",
                )
            )
        else:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-03",
                    rule_name="Projected Gross Margin Health",
                    status="PASS",
                    severity="INFO",
                    evidence=(
                        f"Projected gross margin ({forecast.projected_gross_margin_pct:.1f}%) "
                        f"meets target ({engagement.target_gross_margin_pct:.1f}%)."
                    ),
                    metric_value=forecast.projected_gross_margin_pct,
                    threshold_value=engagement.target_gross_margin_pct - 5.0,
                    recommendation="Maintain current delivery mix.",
                )
            )

    # DG-04: Contractual Milestone Schedule Adherence
    dated_milestones = [m for m in milestones if m.planned_date is not None]
    undated_count = len(milestones) - len(dated_milestones)
    if not dated_milestones:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-04",
                rule_name="Contractual Milestone Schedule Adherence",
                status="NOT_APPLICABLE",
                severity="INFO",
                evidence=(
                    f"No dated milestones available for date-based adherence check "
                    f"({undated_count} undated milestone(s) safely skipped)."
                ),
                metric_value=0.0,
                threshold_value=0.0,
                recommendation="Populate milestone target dates once SOW schedule is finalized.",
            )
        )
    else:
        overdue = [
            m
            for m in dated_milestones
            if m.status != "COMPLETED"
            and m.planned_date is not None
            and m.planned_date < as_of_date
        ]
        undated_note = (
            f" ({undated_count} undated milestone(s) skipped cleanly.)" if undated_count else ""
        )
        if len(overdue) >= 2:
            titles = ", ".join(m.milestone_id for m in overdue)
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-04",
                    rule_name="Contractual Milestone Schedule Adherence",
                    status="FAIL",
                    severity="CRITICAL",
                    evidence=(
                        f"{len(overdue)} contractual milestones are overdue as of "
                        f"{as_of_date.isoformat()}: {titles}.{undated_note}"
                    ),
                    metric_value=float(len(overdue)),
                    threshold_value=1.0,
                    recommendation=(
                        "Convene recovery war-room with client stakeholder to re-baseline "
                        "overdue milestones and clear blockers."
                    ),
                )
            )
        elif len(overdue) == 1:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-04",
                    rule_name="Contractual Milestone Schedule Adherence",
                    status="WARNING",
                    severity="HIGH",
                    evidence=(
                        f"1 milestone ({overdue[0].milestone_id}: {overdue[0].title}) is overdue "
                        f"past {overdue[0].planned_date}.{undated_note}"
                    ),
                    metric_value=1.0,
                    threshold_value=0.0,
                    recommendation="Document formal recovery date and obtain client alignment.",
                )
            )
        else:
            rules.append(
                RuleEvaluationResult(
                    rule_id="DG-04",
                    rule_name="Contractual Milestone Schedule Adherence",
                    status="PASS",
                    severity="INFO",
                    evidence=(
                        f"All {len(dated_milestones)} dated milestones are on schedule as of "
                        f"{as_of_date.isoformat()}.{undated_note}"
                    ),
                    metric_value=0.0,
                    threshold_value=0.0,
                    recommendation="Track upcoming milestone acceptance criteria.",
                )
            )

    # DG-05: Unapproved Timecard Backlog
    unapproved_hours = round(
        sum(
            tc.billable_hours + tc.non_billable_hours for tc in timecards if tc.status != "APPROVED"
        ),
        1,
    )
    if unapproved_hours > 80.0:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-05",
                rule_name="Unapproved Timecard Backlog",
                status="FAIL",
                severity="HIGH",
                evidence=(
                    f"{unapproved_hours:.1f} unapproved hours are pending in DRAFT/SUBMITTED "
                    "timecards, distorting revenue recognition and burn visibility."
                ),
                metric_value=unapproved_hours,
                threshold_value=80.0,
                recommendation="Require delivery manager approval of all pending timesheets within 48 hours.",
            )
        )
    elif unapproved_hours > 40.0:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-05",
                rule_name="Unapproved Timecard Backlog",
                status="WARNING",
                severity="MEDIUM",
                evidence=f"{unapproved_hours:.1f} hours remain unapproved across pending timecards.",
                metric_value=unapproved_hours,
                threshold_value=40.0,
                recommendation="Clear pending timecard approvals before weekly billing cutoff.",
            )
        )
    else:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-05",
                rule_name="Unapproved Timecard Backlog",
                status="PASS",
                severity="INFO",
                evidence=f"Unapproved timecard backlog is low ({unapproved_hours:.1f} hrs <= 40.0 hrs).",
                metric_value=unapproved_hours,
                threshold_value=40.0,
                recommendation="Keep weekly timecard approval cadence active.",
            )
        )

    # DG-06: Consultant Allocation Sustainability
    max_alloc = max((a.allocation_pct for a in allocations), default=0.0)
    overallocated = [a for a in allocations if a.allocation_pct > 100.0]
    if max_alloc > 120.0:
        names = ", ".join(f"{a.consultant_name} ({a.allocation_pct:.0f}%)" for a in overallocated)
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-06",
                rule_name="Consultant Allocation Sustainability",
                status="FAIL",
                severity="HIGH",
                evidence=f"Severe consultant overallocation detected (>120%): {names}.",
                metric_value=max_alloc,
                threshold_value=120.0,
                recommendation=(
                    "Rebalance workload or onboard shadow capacity immediately to mitigate "
                    "burnout and delivery quality risk."
                ),
            )
        )
    elif max_alloc > 100.0:
        names = ", ".join(f"{a.consultant_name} ({a.allocation_pct:.0f}%)" for a in overallocated)
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-06",
                rule_name="Consultant Allocation Sustainability",
                status="WARNING",
                severity="MEDIUM",
                evidence=f"Consultant allocation exceeds 100%: {names}.",
                metric_value=max_alloc,
                threshold_value=100.0,
                recommendation="Review sprint workload and bring allocation to <=100%.",
            )
        )
    else:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-06",
                rule_name="Consultant Allocation Sustainability",
                status="PASS",
                severity="INFO",
                evidence=f"All {len(allocations)} assigned consultants are within 100% capacity (max {max_alloc:.0f}%).",
                metric_value=max_alloc,
                threshold_value=100.0,
                recommendation="Maintain balanced staffing allocations.",
            )
        )

    # DG-07: Executive Sponsor Governance Coverage
    if engagement.executive_sponsor:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-07",
                rule_name="Executive Sponsor Governance Coverage",
                status="PASS",
                severity="INFO",
                evidence=f"Executive sponsor assigned: {engagement.executive_sponsor}.",
                metric_value=1.0,
                threshold_value=1.0,
                recommendation="Keep executive sponsor briefed on monthly steering milestones.",
            )
        )
    elif engagement.contracted_value_usd >= 250_000.0:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-07",
                rule_name="Executive Sponsor Governance Coverage",
                status="FAIL",
                severity="HIGH",
                evidence=(
                    f"No executive sponsor assigned on a ${engagement.contracted_value_usd:,.0f} "
                    "engagement (threshold >= $250,000)."
                ),
                metric_value=0.0,
                threshold_value=1.0,
                recommendation="Assign a Practice Partner or Regional VP sponsor within 5 business days.",
            )
        )
    else:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-07",
                rule_name="Executive Sponsor Governance Coverage",
                status="WARNING",
                severity="LOW",
                evidence="No executive sponsor assigned on engagement below $250,000 threshold.",
                metric_value=0.0,
                threshold_value=1.0,
                recommendation="Consider assigning a practice oversight sponsor.",
            )
        )

    # DG-08: Status Reporting Freshness
    days_stale = max(0, (as_of_date - engagement.last_status_update_date).days)
    if days_stale > 30:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-08",
                rule_name="Status Reporting Freshness",
                status="FAIL",
                severity="HIGH",
                evidence=(
                    f"Last delivery status update was {days_stale} days ago "
                    f"({engagement.last_status_update_date.isoformat()} > 30-day policy limit)."
                ),
                metric_value=float(days_stale),
                threshold_value=30.0,
                recommendation="Publish an updated weekly status report and risk register immediately.",
            )
        )
    elif days_stale > 14:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-08",
                rule_name="Status Reporting Freshness",
                status="WARNING",
                severity="MEDIUM",
                evidence=(
                    f"Status report is {days_stale} days old "
                    f"(last updated {engagement.last_status_update_date.isoformat()})."
                ),
                metric_value=float(days_stale),
                threshold_value=14.0,
                recommendation="Refresh weekly executive status summary.",
            )
        )
    else:
        rules.append(
            RuleEvaluationResult(
                rule_id="DG-08",
                rule_name="Status Reporting Freshness",
                status="PASS",
                severity="INFO",
                evidence=f"Status reporting is current ({days_stale} days since last update).",
                metric_value=float(days_stale),
                threshold_value=14.0,
                recommendation="Continue weekly status updates.",
            )
        )

    pass_count = sum(1 for r in rules if r.status == "PASS")
    warning_count = sum(1 for r in rules if r.status == "WARNING")
    fail_count = sum(1 for r in rules if r.status == "FAIL")
    na_count = sum(1 for r in rules if r.status == "NOT_APPLICABLE")
    critical_fails = sum(1 for r in rules if r.status == "FAIL" and r.severity == "CRITICAL")

    # Deterministic health score & RAG classification
    score = 100
    for rule in rules:
        if rule.status == "FAIL":
            score -= 22 if rule.severity == "CRITICAL" else 14
        elif rule.status == "WARNING":
            score -= 8 if rule.severity == "HIGH" else 5
    score = max(0, min(100, score))

    computed_rag: HealthRagStatus
    if critical_fails >= 1 or fail_count >= 2 or score < 55:
        computed_rag = "RED"
    elif fail_count == 1 or warning_count >= 2 or score < 80:
        computed_rag = "YELLOW"
    else:
        computed_rag = "GREEN"

    requires_escalation = computed_rag == "RED" or critical_fails >= 1

    return HealthEvaluationResponse(
        engagement_id=engagement.engagement_id,
        engagement_name=engagement.engagement_name,
        as_of_date=as_of_date,
        computed_rag_status=computed_rag,
        declared_rag_status=engagement.declared_rag_status,
        health_score=score,
        pass_count=pass_count,
        warning_count=warning_count,
        fail_count=fail_count,
        not_applicable_count=na_count,
        requires_executive_escalation=requires_escalation,
        rules=rules,
    )
