"""Descriptive, schema-validated PSA read tools with comprehensive docstrings and guided errors.

Every tool validates inputs via Pydantic v2 schemas, stores compact snapshots in
ADK session state (when ``tool_context`` is present) so downstream workflow
agents can consume audited evidence without re-fetching, and returns structured
``ToolErrorResponse`` payloads with explicit recovery steps instead of crashing.
"""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from delivery_pulse.data.synthetic_psa_store import get_psa_store
from delivery_pulse.schemas.domain import (
    EngagementListResponse,
    EngagementLookupRequest,
    MilestoneSummaryResponse,
    SowBaselineResponse,
    StaffingSummaryResponse,
    TimecardQueryRequest,
    TimecardSummaryResponse,
)
from delivery_pulse.schemas.errors import ErrorCode, build_tool_error


def _validate_engagement_id_or_error(
    engagement_id: str,
) -> tuple[str | None, dict[str, Any] | None]:
    """Validate engagement ID format and verify existence, returning guided recovery on error."""
    normalized = (engagement_id or "").strip().upper()
    try:
        validated = EngagementLookupRequest(engagement_id=normalized)
    except ValidationError:
        return None, build_tool_error(
            error_code=ErrorCode.INVALID_ENGAGEMENT_ID,
            message=(
                f"Invalid engagement_id '{engagement_id}'. Expected strict pattern "
                "ENG-YYYY-NNN (for example, 'ENG-2026-001')."
            ),
            invalid_input={"engagement_id": engagement_id},
            recovery_steps=[
                "Call `list_active_engagements` to discover valid synthetic engagement IDs.",
                "Match the client or engagement name to its exact ENG-YYYY-NNN identifier.",
                "Retry the lookup tool with the validated ENG-YYYY-NNN identifier.",
            ],
            suggested_next_tools=["list_active_engagements"],
            retryable=True,
        )

    store = get_psa_store()
    if store.get_engagement(validated.engagement_id) is None:
        known_ids = [item.engagement_id for item in store.list_engagements()]
        return None, build_tool_error(
            error_code=ErrorCode.ENGAGEMENT_NOT_FOUND,
            message=(
                f"Engagement '{validated.engagement_id}' was not found in the synthetic PSA store. "
                f"Available engagement IDs: {', '.join(known_ids)}."
            ),
            invalid_input={"engagement_id": validated.engagement_id},
            recovery_steps=[
                "Call `list_active_engagements` to inspect all active engagements and client names.",
                "Confirm the intended engagement ID with the user if the requested ID does not exist.",
            ],
            suggested_next_tools=["list_active_engagements"],
            retryable=True,
        )

    return validated.engagement_id, None


def list_active_engagements(
    stage_filter: str | None = None,
    rag_filter: str | None = None,
) -> dict[str, Any]:
    """List active synthetic consulting engagements for ID discovery and portfolio triage.

    Use this tool whenever the user mentions a client or engagement by name
    instead of an exact ``ENG-YYYY-NNN`` identifier, or asks for an overview of
    the active consulting portfolio. Do NOT use this tool to obtain detailed
    timecards, milestones, or financial forecasts—use the engagement-specific
    tools after retrieving the target ``engagement_id``.

    Args:
        stage_filter: Optional lifecycle stage filter. Valid values:
            ``INITIATION``, ``IN_DELIVERY``, ``AT_RISK``, ``CLOSING``, ``CLOSED``.
        rag_filter: Optional self-reported RAG status filter. Valid values:
            ``GREEN``, ``YELLOW``, ``RED``.

    Returns:
        Validated ``EngagementListResponse`` JSON dictionary containing:
            - ``status``: ``"ok"`` on success or ``"error"`` with recovery steps.
            - ``total_count``: Number of matching engagements.
            - ``engagements``: List of objects with ``engagement_id``,
              ``engagement_name``, ``client_account``, ``stage``,
              ``declared_rag_status``, and ``billing_model``.
    """
    valid_stages = {"INITIATION", "IN_DELIVERY", "AT_RISK", "CLOSING", "CLOSED"}
    valid_rags = {"GREEN", "YELLOW", "RED"}

    normalized_stage = stage_filter.strip().upper() if stage_filter else None
    normalized_rag = rag_filter.strip().upper() if rag_filter else None

    if normalized_stage and normalized_stage not in valid_stages:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Unsupported stage_filter '{stage_filter}'.",
            invalid_input={"stage_filter": stage_filter},
            recovery_steps=[
                f"Use one of the supported stages: {', '.join(sorted(valid_stages))}, "
                "or omit `stage_filter` to list all engagements.",
            ],
            suggested_next_tools=["list_active_engagements"],
        )

    if normalized_rag and normalized_rag not in valid_rags:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Unsupported rag_filter '{rag_filter}'.",
            invalid_input={"rag_filter": rag_filter},
            recovery_steps=[
                "Use one of GREEN, YELLOW, or RED for `rag_filter`, or omit it.",
            ],
            suggested_next_tools=["list_active_engagements"],
        )

    items = get_psa_store().list_engagements()
    if normalized_stage:
        items = [i for i in items if i.stage == normalized_stage]
    if normalized_rag:
        items = [i for i in items if i.declared_rag_status == normalized_rag]

    return EngagementListResponse(
        total_count=len(items),
        engagements=items,
    ).model_dump(mode="json")


def fetch_engagement_overview(
    engagement_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Fetch authoritative metadata, commercial terms, and sponsor info for one engagement.

    Retrieves the engagement's client account, practice area, billing model,
    contracted value, target gross margin, delivery manager, executive sponsor,
    SOW baseline reference ID, and self-reported RAG status.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``
            (for example, ``ENG-2026-002``).

    Returns:
        A JSON dictionary with ``status="ok"`` and ``engagement`` containing the
        validated ``EngagementOverview`` schema, or a guided ``ToolErrorResponse``
        directing you to call ``list_active_engagements`` if the ID is invalid.
    """
    valid_id, error = _validate_engagement_id_or_error(engagement_id)
    if error is not None or valid_id is None:
        return error or build_tool_error(
            error_code=ErrorCode.INTERNAL_ERROR,
            message="Unexpected engagement validation failure.",
            recovery_steps=["Call `list_active_engagements` and retry with a valid ID."],
            suggested_next_tools=["list_active_engagements"],
        )

    overview = get_psa_store().get_engagement(valid_id)
    assert overview is not None
    result = {"status": "ok", "engagement": overview.model_dump(mode="json")}

    if tool_context is not None:
        tool_context.state["active_engagement_id"] = valid_id
        tool_context.state[f"psa_overview:{valid_id}"] = overview.model_dump(mode="json")

    return result


def list_engagement_staffing_allocations(
    engagement_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """List consultant staffing allocations, bill/cost rates, and overallocation flags.

    Use this tool to inspect team composition, planned hours, and whether any
    assigned consultant exceeds 100% sustainable utilization.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.

    Returns:
        Validated ``StaffingSummaryResponse`` JSON dictionary containing
        ``total_consultants``, ``total_planned_hours``,
        ``overallocated_consultants`` (names over 100%), and ``allocations``.
    """
    valid_id, error = _validate_engagement_id_or_error(engagement_id)
    if error is not None or valid_id is None:
        return error  # type: ignore[return-value]

    allocations = get_psa_store().get_allocations(valid_id)
    overallocated = [
        f"{a.consultant_name} ({a.allocation_pct:.0f}%)"
        for a in allocations
        if a.allocation_pct > 100.0
    ]
    response = StaffingSummaryResponse(
        engagement_id=valid_id,
        total_consultants=len(allocations),
        total_planned_hours=round(sum(a.planned_hours for a in allocations), 1),
        overallocated_consultants=overallocated,
        allocations=allocations,
    )
    payload = response.model_dump(mode="json")
    if tool_context is not None:
        tool_context.state[f"psa_staffing:{valid_id}"] = {
            "total_consultants": response.total_consultants,
            "total_planned_hours": response.total_planned_hours,
            "overallocated_consultants": overallocated,
        }
    return payload


def list_engagement_timecard_entries(
    engagement_id: str,
    include_drafts: bool = True,
    max_entries: int = 50,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """List weekly billable/non-billable timecard entries and unapproved backlog totals.

    Computes exact approved vs. unapproved hour totals while bounding the
    returned entry list via ``max_entries`` to prevent context-window bloat.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.
        include_drafts: When True (default), includes ``DRAFT`` and ``SUBMITTED``
            timecards alongside ``APPROVED`` entries so approval backlog is visible.
        max_entries: Maximum individual timecard rows returned (1 to 200).

    Returns:
        Validated ``TimecardSummaryResponse`` JSON dictionary containing
        ``total_billable_hours``, ``total_non_billable_hours``,
        ``approved_hours``, ``unapproved_hours``, ``unapproved_entry_count``,
        and bounded ``entries``.
    """
    normalized_id = (engagement_id or "").strip().upper()
    try:
        req = TimecardQueryRequest(
            engagement_id=normalized_id,
            include_drafts=include_drafts,
            max_entries=max_entries,
        )
    except ValidationError as exc:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Invalid arguments for list_engagement_timecard_entries: {exc.errors()[0]['msg']}",
            invalid_input={
                "engagement_id": engagement_id,
                "include_drafts": include_drafts,
                "max_entries": max_entries,
            },
            recovery_steps=[
                "Ensure `engagement_id` matches ENG-YYYY-NNN (call `list_active_engagements` if unsure).",
                "Ensure `max_entries` is an integer between 1 and 200.",
            ],
            suggested_next_tools=["list_active_engagements"],
        )

    valid_id, error = _validate_engagement_id_or_error(req.engagement_id)
    if error is not None or valid_id is None:
        return error  # type: ignore[return-value]

    entries = get_psa_store().get_timecards(valid_id, include_drafts=req.include_drafts)
    total_billable = round(sum(e.billable_hours for e in entries), 1)
    total_non_billable = round(sum(e.non_billable_hours for e in entries), 1)
    approved_hours = round(
        sum(e.billable_hours + e.non_billable_hours for e in entries if e.status == "APPROVED"),
        1,
    )
    unapproved_entries = [e for e in entries if e.status != "APPROVED"]
    unapproved_hours = round(
        sum(e.billable_hours + e.non_billable_hours for e in unapproved_entries),
        1,
    )
    bounded_entries = entries[: req.max_entries]

    response = TimecardSummaryResponse(
        engagement_id=valid_id,
        total_billable_hours=total_billable,
        total_non_billable_hours=total_non_billable,
        approved_hours=approved_hours,
        unapproved_hours=unapproved_hours,
        unapproved_entry_count=len(unapproved_entries),
        returned_entry_count=len(bounded_entries),
        total_entry_count=len(entries),
        entries=bounded_entries,
    )
    payload = response.model_dump(mode="json")
    if tool_context is not None:
        tool_context.state[f"psa_timecards:{valid_id}"] = {
            "total_billable_hours": total_billable,
            "total_non_billable_hours": total_non_billable,
            "unapproved_hours": unapproved_hours,
        }
    return payload


def list_engagement_milestones(
    engagement_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """List contractual and delivery milestones including completion, overdue, and undated counts.

    Milestones with ``planned_date=None`` are reported under ``missing_date_count``
    so schedule governance rules can skip undated placeholders cleanly without
    raising errors.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.

    Returns:
        Validated ``MilestoneSummaryResponse`` JSON dictionary containing
        ``total_milestones``, ``completed_count``, ``overdue_count``,
        ``missing_date_count``, and ``milestones``.
    """
    valid_id, error = _validate_engagement_id_or_error(engagement_id)
    if error is not None or valid_id is None:
        return error  # type: ignore[return-value]

    milestones = get_psa_store().get_milestones(valid_id)
    response = MilestoneSummaryResponse(
        engagement_id=valid_id,
        total_milestones=len(milestones),
        completed_count=sum(1 for m in milestones if m.status == "COMPLETED"),
        overdue_count=sum(1 for m in milestones if m.status == "OVERDUE"),
        missing_date_count=sum(1 for m in milestones if m.planned_date is None),
        milestones=milestones,
    )
    payload = response.model_dump(mode="json")
    if tool_context is not None:
        tool_context.state[f"psa_milestones:{valid_id}"] = {
            "total_milestones": response.total_milestones,
            "overdue_count": response.overdue_count,
            "missing_date_count": response.missing_date_count,
        }
    return payload


def fetch_sow_baseline_estimate(
    engagement_id: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Fetch the approved Statement of Work (SOW) baseline hours, budget, and cost estimate.

    If an engagement is in early advisory/discovery without an approved SOW
    baseline, returns ``status="ok"`` with ``has_sow_baseline=False`` and an
    explanatory ``note`` (never an error), signaling that financial burn and
    margin variance rules must be treated as ``NOT_APPLICABLE``.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.

    Returns:
        Validated ``SowBaselineResponse`` JSON dictionary with ``has_sow_baseline``,
        optional ``baseline`` (``SowBaselineEstimate``), and ``note``.
    """
    valid_id, error = _validate_engagement_id_or_error(engagement_id)
    if error is not None or valid_id is None:
        return error  # type: ignore[return-value]

    baseline = get_psa_store().get_sow_baseline(valid_id)
    if baseline is None:
        response = SowBaselineResponse(
            engagement_id=valid_id,
            has_sow_baseline=False,
            baseline=None,
            note=(
                "No approved SOW baseline exists for this engagement. Financial burn "
                "variance and margin checks should be marked NOT_APPLICABLE."
            ),
        )
    else:
        response = SowBaselineResponse(
            engagement_id=valid_id,
            has_sow_baseline=True,
            baseline=baseline,
            note=f"Approved SOW baseline {baseline.estimate_id} ({baseline.version}) found.",
        )

    payload = response.model_dump(mode="json")
    if tool_context is not None:
        tool_context.state[f"psa_sow_baseline:{valid_id}"] = {
            "has_sow_baseline": response.has_sow_baseline,
            "estimate_id": baseline.estimate_id if baseline else None,
        }
    return payload
