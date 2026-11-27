"""High-stakes HITL-gated tools and LoopAgent approval exit tool.

High-stakes mutating actions (executive steering escalations and SOW change
orders) enforce BOTH:
1. Read-before-write audit verification (engagement must have an audit in session state).
2. Explicit Human-in-the-Loop (HITL) pause via ADK's ``tool_context.request_confirmation()``
   and ``tool_context.tool_confirmation`` before executing any state-changing action.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from delivery_pulse.data.synthetic_psa_store import get_psa_store
from delivery_pulse.observability.logging import get_logger
from delivery_pulse.schemas.domain import ChangeOrderRequest, ExecutiveEscalationRequest
from delivery_pulse.schemas.errors import ErrorCode, build_tool_error
from delivery_pulse.schemas.reports import (
    ChangeOrderResponse,
    ExecutiveEscalationResponse,
    HITLConfirmationPayload,
)
from delivery_pulse.security.secrets import get_secret_provider
from delivery_pulse.tools.psa_tools import _validate_engagement_id_or_error

logger = get_logger("delivery_pulse.tools.hitl")

HIGH_STAKES_TOOLS: frozenset[str] = frozenset(
    {
        "submit_executive_escalation_alert",
        "request_change_order_approval",
    }
)


def _is_human_confirmed(tool_context: ToolContext | None) -> bool:
    """Check whether ADK's ToolConfirmation explicitly approved this tool invocation."""
    if tool_context is None:
        return False
    confirmation = getattr(tool_context, "tool_confirmation", None)
    return bool(confirmation is not None and getattr(confirmation, "confirmed", False))


def submit_executive_escalation_alert(
    engagement_id: str,
    severity: str,
    recipient_group: str,
    executive_summary: str,
    recommended_actions: list[str],
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Dispatch a high-stakes executive governance escalation alert (requires HITL approval).

    Use this tool ONLY after ``evaluate_engagement_health_rules`` has audited the
    target engagement and identified HIGH or CRITICAL delivery risk. On the
    first invocation without explicit human confirmation, this tool invokes
    ADK's ``tool_context.request_confirmation()`` hook, halts execution, and
    returns a ``pending_human_confirmation`` payload for human operator sign-off.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.
        severity: Escalation severity; must be ``HIGH`` or ``CRITICAL``.
        recipient_group: Target executive distribution group. Must be one of
            ``regional_delivery_vp``, ``executive_steering_committee``, or
            ``practice_finance_council``.
        executive_summary: Concise factual summary (20-1500 chars) grounded in
            audited deterministic rule metrics.
        recommended_actions: Non-empty list (1-8 items) of concrete executive asks.

    Returns:
        - ``HITLConfirmationPayload`` (``status="pending_human_confirmation"``)
          when awaiting human confirmation.
        - ``ExecutiveEscalationResponse`` (``status="dispatched"``) after
          explicit human confirmation.
        - ``ToolErrorResponse`` with recovery steps on validation or precondition failure.
    """
    try:
        req = ExecutiveEscalationRequest(
            engagement_id=(engagement_id or "").strip().upper(),
            severity=severity.strip().upper(),  # type: ignore[arg-type]
            recipient_group=recipient_group.strip().lower(),  # type: ignore[arg-type]
            executive_summary=executive_summary.strip(),
            recommended_actions=[a.strip() for a in recommended_actions if a and a.strip()],
        )
    except ValidationError as exc:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Invalid escalation alert request: {exc.errors()[0]['msg']}",
            invalid_input={
                "engagement_id": engagement_id,
                "severity": severity,
                "recipient_group": recipient_group,
            },
            recovery_steps=[
                "Verify engagement_id matches ENG-YYYY-NNN.",
                "Set severity to HIGH or CRITICAL.",
                "Set recipient_group to regional_delivery_vp, executive_steering_committee, or practice_finance_council.",
                "Provide a factual executive_summary (>= 20 chars) and at least 1 recommended action.",
            ],
            suggested_next_tools=["evaluate_engagement_health_rules"],
        )

    valid_id, id_err = _validate_engagement_id_or_error(req.engagement_id)
    if id_err is not None or valid_id is None:
        return id_err  # type: ignore[return-value]

    # Read-before-write safety check: require deterministic audit in session state.
    if tool_context is not None:
        audited_ids = set(tool_context.state.get("audited_engagements", []))
        if valid_id not in audited_ids:
            return build_tool_error(
                error_code=ErrorCode.AUDIT_REQUIRED_BEFORE_ACTION,
                message=(
                    f"Cannot escalate '{valid_id}' before running a deterministic health audit "
                    "in this session."
                ),
                invalid_input={"engagement_id": valid_id},
                recovery_steps=[
                    f"Call `evaluate_engagement_health_rules(engagement_id='{valid_id}')` first.",
                    "Ground the executive_summary in the audited RAG status and rule findings.",
                    "Retry `submit_executive_escalation_alert` after the audit completes.",
                ],
                suggested_next_tools=["evaluate_engagement_health_rules"],
            )

    # Explicit Human-in-the-Loop confirmation pause gate.
    if not _is_human_confirmed(tool_context):
        impact_summary = {
            "engagement_id": valid_id,
            "severity": req.severity,
            "recipient_group": req.recipient_group,
            "executive_summary": req.executive_summary,
            "recommended_actions": req.recommended_actions,
        }
        confirmation_prompt = (
            f"HUMAN APPROVAL REQUIRED: Dispatch {req.severity} executive escalation alert "
            f"for {valid_id} to '{req.recipient_group}'?"
        )
        if tool_context is not None and hasattr(tool_context, "request_confirmation"):
            tool_context.request_confirmation(
                hint=confirmation_prompt,
                payload=impact_summary,
            )
        logger.info(
            "hitl_confirmation_requested",
            action_type="executive_escalation_alert",
            engagement_id=valid_id,
            severity=req.severity,
            recipient_group=req.recipient_group,
        )
        return HITLConfirmationPayload(
            action_type="executive_escalation_alert",
            engagement_id=valid_id,
            confirmation_prompt=confirmation_prompt,
            impact_summary=impact_summary,
            how_to_approve=(
                "Approve the pending ADK ToolConfirmation prompt in the UI/client to "
                "dispatch this escalation alert, or reject to cancel."
            ),
        ).model_dump(mode="json")

    # Resolve optional webhook secret securely via SecretProvider (never hardcoded).
    webhook_secret = get_secret_provider().get_secret(
        "delivery-pulse-escalation-webhook",
        env_var="DELIVERY_PULSE_ESCALATION_WEBHOOK",
        required=False,
    )
    delivery_channel = (
        "secret_manager_webhook" if webhook_secret is not None else "synthetic_audit_ledger"
    )

    ticket_id = f"ESC-{valid_id[-3:]}-{uuid.uuid4().hex[:6].upper()}"
    get_psa_store().record_escalation(
        {
            "ticket_id": ticket_id,
            "engagement_id": valid_id,
            "severity": req.severity,
            "recipient_group": req.recipient_group,
            "delivery_channel": delivery_channel,
        }
    )
    logger.info(
        "hitl_action_dispatched",
        action_type="executive_escalation_alert",
        ticket_id=ticket_id,
        engagement_id=valid_id,
        delivery_channel=delivery_channel,
    )
    return ExecutiveEscalationResponse(
        escalation_ticket_id=ticket_id,
        engagement_id=valid_id,
        severity=req.severity,
        recipient_group=req.recipient_group,
        audit_note=(
            f"Human-confirmed escalation recorded via {delivery_channel} "
            "(strictly synthetic demonstration environment)."
        ),
    ).model_dump(mode="json")


def request_change_order_approval(
    engagement_id: str,
    requested_budget_delta_usd: float,
    requested_additional_hours: float,
    business_justification: str,
    proposed_new_end_date: str | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Initiate a formal SOW change order approval request (requires HITL approval).

    High-stakes commercial action that proposes amending a consulting
    engagement's Statement of Work funding and hours baseline. Enforces both
    prior health audit verification and explicit Human-in-the-Loop confirmation
    via ADK's ``tool_context.request_confirmation()`` hook.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.
        requested_budget_delta_usd: Additional SOW funding requested in USD
            (must be > 0 and <= 5,000,000).
        requested_additional_hours: Additional consulting hours covered by the
            amendment (must be > 0 and <= 25,000).
        business_justification: Audited rationale (20-1500 chars) tying burn
            variance or scope changes to this request.
        proposed_new_end_date: Optional revised completion date in ISO format
            (``YYYY-MM-DD``).

    Returns:
        - ``HITLConfirmationPayload`` when awaiting human operator confirmation.
        - ``ChangeOrderResponse`` after explicit human approval.
        - ``ToolErrorResponse`` with recovery instructions if inputs are invalid.
    """
    parsed_end_date: date | None = None
    if proposed_new_end_date:
        try:
            parsed_end_date = date.fromisoformat(proposed_new_end_date.strip())
        except ValueError:
            return build_tool_error(
                error_code=ErrorCode.VALIDATION_ERROR,
                message=f"Invalid proposed_new_end_date '{proposed_new_end_date}'. Use YYYY-MM-DD.",
                invalid_input={"proposed_new_end_date": proposed_new_end_date},
                recovery_steps=["Pass proposed_new_end_date in ISO YYYY-MM-DD format or omit it."],
                suggested_next_tools=["request_change_order_approval"],
            )

    try:
        req = ChangeOrderRequest(
            engagement_id=(engagement_id or "").strip().upper(),
            requested_budget_delta_usd=requested_budget_delta_usd,
            requested_additional_hours=requested_additional_hours,
            business_justification=business_justification.strip(),
            proposed_new_end_date=parsed_end_date,
        )
    except ValidationError as exc:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Invalid change order request: {exc.errors()[0]['msg']}",
            invalid_input={
                "engagement_id": engagement_id,
                "requested_budget_delta_usd": requested_budget_delta_usd,
                "requested_additional_hours": requested_additional_hours,
            },
            recovery_steps=[
                "Ensure engagement_id matches ENG-YYYY-NNN.",
                "Provide positive requested_budget_delta_usd (<= $5M) and requested_additional_hours (<= 25,000).",
                "Provide a business_justification of at least 20 characters citing forecast metrics.",
            ],
            suggested_next_tools=["compute_margin_and_burn_forecast"],
        )

    valid_id, id_err = _validate_engagement_id_or_error(req.engagement_id)
    if id_err is not None or valid_id is None:
        return id_err  # type: ignore[return-value]

    if tool_context is not None:
        audited_ids = set(tool_context.state.get("audited_engagements", []))
        if valid_id not in audited_ids:
            return build_tool_error(
                error_code=ErrorCode.AUDIT_REQUIRED_BEFORE_ACTION,
                message=(
                    f"Cannot submit a change order for '{valid_id}' before auditing engagement "
                    "health and burn forecast in this session."
                ),
                invalid_input={"engagement_id": valid_id},
                recovery_steps=[
                    f"Call `evaluate_engagement_health_rules(engagement_id='{valid_id}')`.",
                    f"Call `compute_margin_and_burn_forecast(engagement_id='{valid_id}')`.",
                    "Retry `request_change_order_approval` grounded in audited overrun numbers.",
                ],
                suggested_next_tools=[
                    "evaluate_engagement_health_rules",
                    "compute_margin_and_burn_forecast",
                ],
            )

    if not _is_human_confirmed(tool_context):
        impact_summary = {
            "engagement_id": valid_id,
            "requested_budget_delta_usd": req.requested_budget_delta_usd,
            "requested_additional_hours": req.requested_additional_hours,
            "proposed_new_end_date": (
                req.proposed_new_end_date.isoformat() if req.proposed_new_end_date else None
            ),
            "business_justification": req.business_justification,
        }
        confirmation_prompt = (
            f"HUMAN APPROVAL REQUIRED: Submit SOW Change Order for {valid_id} requesting "
            f"+${req.requested_budget_delta_usd:,.2f} and +{req.requested_additional_hours:,.1f} hrs?"
        )
        if tool_context is not None and hasattr(tool_context, "request_confirmation"):
            tool_context.request_confirmation(
                hint=confirmation_prompt,
                payload=impact_summary,
            )
        logger.info(
            "hitl_confirmation_requested",
            action_type="change_order_approval",
            engagement_id=valid_id,
            requested_budget_delta_usd=req.requested_budget_delta_usd,
        )
        return HITLConfirmationPayload(
            action_type="change_order_approval",
            engagement_id=valid_id,
            confirmation_prompt=confirmation_prompt,
            impact_summary=impact_summary,
            how_to_approve=(
                "Approve the pending ADK ToolConfirmation prompt to route this SOW change "
                "order to Finance & Client Contracting, or reject to cancel."
            ),
        ).model_dump(mode="json")

    change_order_id = f"CR-{valid_id[-3:]}-{uuid.uuid4().hex[:6].upper()}"
    get_psa_store().record_change_order(
        {
            "change_order_id": change_order_id,
            "engagement_id": valid_id,
            "requested_budget_delta_usd": req.requested_budget_delta_usd,
            "requested_additional_hours": req.requested_additional_hours,
        }
    )
    logger.info(
        "hitl_action_dispatched",
        action_type="change_order_approval",
        change_order_id=change_order_id,
        engagement_id=valid_id,
    )
    return ChangeOrderResponse(
        change_order_id=change_order_id,
        engagement_id=valid_id,
        requested_budget_delta_usd=req.requested_budget_delta_usd,
        requested_additional_hours=req.requested_additional_hours,
        audit_note=(
            "Human-confirmed change order recorded in synthetic commercial ledger "
            "(strictly synthetic demonstration environment)."
        ),
    ).model_dump(mode="json")


def approve_remediation_plan(
    quality_score: float,
    approval_summary: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Approve the drafted remediation plan and terminate the ADK LoopAgent refinement cycle.

    Call this tool ONLY from ``governance_critic_evaluator`` when the draft
    remediation plan achieves ``quality_score >= 0.85``, matches all audited
    metrics without hallucination, and respects all HITL/policy rules.

    Args:
        quality_score: Composite self-evaluation score in ``[0.0, 1.0]``.
            Must be >= 0.85 to approve and exit the loop.
        approval_summary: Concise justification summarizing evidence grounding
            and policy verification.

    Returns:
        Dictionary confirming loop exit (``approved=True``) or guided error if
        ``quality_score < 0.85``.
    """
    if quality_score < 0.85 or quality_score > 1.0:
        return build_tool_error(
            error_code=ErrorCode.POLICY_BLOCKED,
            message=(
                f"Cannot approve remediation plan with quality_score={quality_score}. "
                "Minimum required self-evaluation threshold is 0.85 (max 1.0)."
            ),
            invalid_input={"quality_score": quality_score},
            recovery_steps=[
                "Do not call `approve_remediation_plan` when quality_score < 0.85.",
                "Return itemized revision instructions so the Remediation Strategist improves the plan.",
            ],
            suggested_next_tools=[],
        )

    if tool_context is not None:
        tool_context.state["remediation_plan_approved"] = True
        tool_context.state["remediation_quality_score"] = round(quality_score, 3)
        tool_context.actions.escalate = True

    return {
        "status": "ok",
        "approved": True,
        "quality_score": round(quality_score, 3),
        "approval_summary": approval_summary.strip(),
    }
