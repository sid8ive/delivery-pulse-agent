"""Long-term governance memory tools with automatic PII scrubbing and async persistence."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from delivery_pulse.memory.async_consolidator import get_memory_consolidator
from delivery_pulse.observability.pii_redactor import get_pii_redactor
from delivery_pulse.schemas.domain import GovernanceNoteRequest, MemoryRecallRequest
from delivery_pulse.schemas.errors import ErrorCode, build_tool_error
from delivery_pulse.tools.psa_tools import _validate_engagement_id_or_error


async def save_engagement_governance_note(
    engagement_id: str,
    category: str,
    note_text: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Persist a cross-session governance decision or stakeholder preference into long-term memory.

    Automatically scrubs PII (emails, phone numbers, SSNs, API keys) BEFORE
    enqueuing the note to the non-blocking ``AsyncMemoryConsolidator`` so UI
    turns remain responsive.

    Args:
        engagement_id: Exact synthetic engagement ID matching ``ENG-YYYY-NNN``.
        category: Memory classification tag. Must be one of ``decision``,
            ``risk_acceptance``, ``stakeholder_preference``, or ``remediation_note``.
        note_text: Concise governance note (10-2000 chars) to retain across sessions.

    Returns:
        JSON dictionary confirming that the PII-scrubbed note was enqueued for
        asynchronous long-term memory persistence, along with any redaction counts.
    """
    try:
        req = GovernanceNoteRequest(
            engagement_id=(engagement_id or "").strip().upper(),
            category=category.strip().lower(),  # type: ignore[arg-type]
            note_text=note_text.strip(),
        )
    except ValidationError as exc:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Invalid governance note request: {exc.errors()[0]['msg']}",
            invalid_input={"engagement_id": engagement_id, "category": category},
            recovery_steps=[
                "Verify engagement_id matches ENG-YYYY-NNN.",
                "Use category: decision, risk_acceptance, stakeholder_preference, or remediation_note.",
                "Ensure note_text is between 10 and 2000 characters.",
            ],
            suggested_next_tools=["list_active_engagements"],
        )

    valid_id, id_err = _validate_engagement_id_or_error(req.engagement_id)
    if id_err is not None or valid_id is None:
        return id_err  # type: ignore[return-value]

    redaction = get_pii_redactor().redact_text(req.note_text)
    app_name = "delivery_pulse"
    user_id = "default_user"
    if tool_context is not None:
        inv_ctx = getattr(tool_context, "_invocation_context", None)
        if inv_ctx is not None:
            app_name = getattr(inv_ctx, "app_name", app_name) or app_name
            user_id = getattr(inv_ctx, "user_id", user_id) or user_id

    consolidator = get_memory_consolidator()
    job_id = await consolidator.enqueue_governance_note(
        app_name=app_name,
        user_id=user_id,
        engagement_id=valid_id,
        category=req.category,
        note_text=redaction.redacted_text,
    )

    return {
        "status": "queued_async",
        "job_id": job_id,
        "engagement_id": valid_id,
        "category": req.category,
        "stored_preview": redaction.redacted_text[:160],
        "pii_redacted": redaction.had_redactions,
        "redaction_counts": redaction.redaction_counts,
    }


async def recall_delivery_governance_memory(
    query: str,
    top_k: int = 5,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Search persistent semantic long-term memory for past decisions and preferences.

    Use this tool when starting an engagement review or answering follow-up
    questions that may depend on historical executive decisions, risk
    acceptances, or prior remediation notes stored across sessions.

    Args:
        query: Natural-language search query (3-500 chars), e.g.,
            ``"ENG-2026-002 margin risk acceptance"``.
        top_k: Maximum number of ranked memory entries to return (1-20).

    Returns:
        JSON dictionary with ``status="ok"``, ``match_count``, and ranked
        ``memories`` entries containing ``text``, ``author``, ``timestamp``,
        and ``metadata``.
    """
    try:
        req = MemoryRecallRequest(query=(query or "").strip(), top_k=top_k)
    except ValidationError as exc:
        return build_tool_error(
            error_code=ErrorCode.VALIDATION_ERROR,
            message=f"Invalid memory recall query: {exc.errors()[0]['msg']}",
            invalid_input={"query": query, "top_k": top_k},
            recovery_steps=[
                "Provide a search query of 3 to 500 characters and top_k between 1 and 20.",
            ],
            suggested_next_tools=["recall_delivery_governance_memory"],
        )

    matches: list[dict[str, Any]] = []
    if tool_context is not None and hasattr(tool_context, "search_memory"):
        try:
            response = await tool_context.search_memory(req.query)
            for entry in response.memories[: req.top_k]:
                text_parts: list[str] = [
                    p.text
                    for p in (entry.content.parts or [])
                    if isinstance(getattr(p, "text", None), str) and p.text
                ]
                matches.append(
                    {
                        "id": entry.id,
                        "author": entry.author,
                        "timestamp": entry.timestamp,
                        "text": " ".join(text_parts),
                        "metadata": entry.custom_metadata,
                    }
                )
        except ValueError:
            # No memory service attached to Runner; fall back to local consolidator backing store.
            pass

    if not matches:
        consolidator = get_memory_consolidator()
        response = await consolidator.search_direct(
            app_name="delivery_pulse",
            user_id="default_user",
            query=req.query,
            top_k=req.top_k,
        )
        for entry in response.memories[: req.top_k]:
            text_parts = [
                p.text
                for p in (entry.content.parts or [])
                if isinstance(getattr(p, "text", None), str) and p.text
            ]
            matches.append(
                {
                    "id": entry.id,
                    "author": entry.author,
                    "timestamp": entry.timestamp,
                    "text": " ".join(text_parts),
                    "metadata": entry.custom_metadata,
                }
            )

    return {
        "status": "ok",
        "query": req.query,
        "match_count": len(matches),
        "memories": matches,
    }
