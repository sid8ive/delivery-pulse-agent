"""Unit tests for persistent sessions, vector memory, async consolidation, and compaction."""

from __future__ import annotations

from pathlib import Path

import pytest
from google.adk.memory.memory_entry import MemoryEntry
from google.genai import types

from delivery_pulse.config import Settings
from delivery_pulse.memory.async_consolidator import (
    AsyncMemoryConsolidator,
    set_memory_consolidator,
)
from delivery_pulse.memory.compaction import (
    SlidingWindowContextCompactor,
    build_context_cache_config,
    build_events_compaction_config,
)
from delivery_pulse.memory.session_factory import create_session_service
from delivery_pulse.memory.vector_memory import PersistentVectorMemoryService
from delivery_pulse.tools.memory_tools import (
    recall_delivery_governance_memory,
    save_engagement_governance_note,
)


@pytest.mark.asyncio
async def test_persistent_sqlite_session_service_persists_state_across_instances(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'persisted_sessions.db'}"
    cfg = Settings(session_backend="sqlite", session_db_url=db_url)

    svc1 = create_session_service(cfg)
    created = await svc1.create_session(
        app_name="delivery_pulse",
        user_id="user-1",
        session_id="sess-001",
        state={"active_engagement_id": "ENG-2026-002"},
    )
    assert created.state["active_engagement_id"] == "ENG-2026-002"

    # Second independent DatabaseSessionService instance reads back persisted state.
    svc2 = create_session_service(cfg)
    loaded = await svc2.get_session(
        app_name="delivery_pulse",
        user_id="user-1",
        session_id="sess-001",
    )
    assert loaded is not None
    assert loaded.state["active_engagement_id"] == "ENG-2026-002"


@pytest.mark.asyncio
async def test_persistent_vector_memory_scrubs_pii_and_recalls_semantically(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "vector_mem.db"
    mem1 = PersistentVectorMemoryService(db_path=db_path)

    await mem1.add_memory(
        app_name="delivery_pulse",
        user_id="pm-lead",
        memories=[
            MemoryEntry(
                id="m-1",
                author="pm_lead",
                content=types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "ENG-2026-002 steering decision: client sponsor sponsor@example.com "
                                "approved a fixed-fee margin recovery sprint."
                            )
                        )
                    ],
                ),
                custom_metadata={"engagement_id": "ENG-2026-002"},
            )
        ],
    )

    # Re-open from disk to prove persistence across process restarts.
    mem2 = PersistentVectorMemoryService(db_path=db_path)
    resp = await mem2.search_memory(
        app_name="delivery_pulse",
        user_id="pm-lead",
        query="ENG-2026-002 fixed-fee margin recovery steering decision",
    )
    assert len(resp.memories) == 1
    stored_text = resp.memories[0].content.parts[0].text
    assert stored_text is not None
    assert "sponsor@example.com" not in stored_text
    assert "[REDACTED_EMAIL]" in stored_text


@pytest.mark.asyncio
async def test_async_memory_consolidator_and_memory_tools_work_non_blocking(
    tmp_path: Path,
) -> None:
    mem_svc = PersistentVectorMemoryService(db_path=tmp_path / "async_mem.db")
    consolidator = AsyncMemoryConsolidator(memory_service=mem_svc)
    set_memory_consolidator(consolidator)
    try:
        save_res = await save_engagement_governance_note(
            engagement_id="ENG-2026-005",
            category="risk_acceptance",
            note_text=(
                "Finance council accepted interim margin risk pending change order; "
                "do not email private@example.com."
            ),
        )
        assert save_res["status"] == "queued_async"
        assert save_res["pii_redacted"] is True

        await consolidator.drain(timeout=3.0)
        assert consolidator.completed_jobs == 1

        recall_res = await recall_delivery_governance_memory(
            query="ENG-2026-005 finance council margin risk change order",
            top_k=3,
        )
        assert recall_res["status"] == "ok"
        assert recall_res["match_count"] >= 1
        assert "private@example.com" not in recall_res["memories"][0]["text"]
    finally:
        await consolidator.shutdown()
        set_memory_consolidator(None)


def test_adk_compaction_and_sliding_window_token_guard() -> None:
    cfg = Settings(
        compaction_interval=4,
        compaction_overlap_size=1,
        enable_context_caching=True,
        context_cache_min_tokens=1024,
    )
    compaction_cfg = build_events_compaction_config(cfg)
    assert compaction_cfg.compaction_interval == 4
    assert compaction_cfg.overlap_size == 1

    cache_cfg = build_context_cache_config(cfg)
    assert cache_cfg is not None
    assert cache_cfg.min_tokens == 1024

    # Sliding window compactor condenses oversized histories cleanly
    compactor = SlidingWindowContextCompactor(max_tokens=150, keep_recent_messages=3)
    long_history = [
        types.Content(
            role="user", parts=[types.Part.from_text(text=f"Message {i}: " + "audit " * 40)]
        )
        for i in range(10)
    ]
    compacted, report = compactor.compact_if_needed(long_history)
    assert report.compacted is True
    assert report.dropped_message_count == 6
    assert report.estimated_tokens_after < report.estimated_tokens_before
    assert len(compacted) == 5
