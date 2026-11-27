"""Non-blocking asynchronous memory consolidation worker pipeline.

Decouples expensive PII scrubbing, fact consolidation, and vector memory
persistence from the interactive agent response path using background
``asyncio.Task`` workers and an ``asyncio.Queue`` so UI streaming is never blocked.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from google.adk.memory import BaseMemoryService
from google.adk.memory.base_memory_service import SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry
from google.adk.sessions.session import Session
from google.genai import types

from delivery_pulse.memory.vector_memory import create_memory_service
from delivery_pulse.observability.logging import get_logger
from delivery_pulse.observability.pii_redactor import PIIRedactor, get_pii_redactor

logger = get_logger("delivery_pulse.memory.async_consolidator")


@dataclass(slots=True)
class ConsolidationJob:
    """Unit of asynchronous memory persistence work."""

    job_id: str
    kind: str  # "note" | "session"
    app_name: str
    user_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    session: Session | None = None


class AsyncMemoryConsolidator:
    """Background async worker that scrubs PII and consolidates memories off the hot path."""

    def __init__(
        self,
        memory_service: BaseMemoryService | None = None,
        *,
        redactor: PIIRedactor | None = None,
        max_queue_size: int = 256,
    ) -> None:
        self._memory_service = memory_service or create_memory_service()
        self._redactor = redactor or get_pii_redactor()
        self._queue: asyncio.Queue[ConsolidationJob] = asyncio.Queue(maxsize=max_queue_size)
        self._worker_task: asyncio.Task[None] | None = None
        self._completed_jobs: int = 0
        self._failed_jobs: int = 0

    @property
    def memory_service(self) -> BaseMemoryService:
        return self._memory_service

    @property
    def completed_jobs(self) -> int:
        return self._completed_jobs

    @property
    def failed_jobs(self) -> int:
        return self._failed_jobs

    def _ensure_worker_started(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(
                self._worker_loop(),
                name="delivery-pulse-memory-consolidator",
            )

    async def enqueue_governance_note(
        self,
        *,
        app_name: str,
        user_id: str,
        engagement_id: str,
        category: str,
        note_text: str,
    ) -> str:
        """Schedule PII-scrubbed note persistence asynchronously without blocking the caller."""
        self._ensure_worker_started()
        job_id = f"memjob-{uuid.uuid4().hex[:10]}"
        job = ConsolidationJob(
            job_id=job_id,
            kind="note",
            app_name=app_name,
            user_id=user_id,
            payload={
                "engagement_id": engagement_id,
                "category": category,
                "note_text": note_text,
            },
        )
        self._queue.put_nowait(job)
        logger.info(
            "async_memory_job_enqueued",
            job_id=job_id,
            kind="note",
            engagement_id=engagement_id,
            queue_depth=self._queue.qsize(),
        )
        return job_id

    def schedule_session_consolidation(self, session: Session) -> str:
        """Fire-and-forget session consolidation triggered from ADK ``after_agent_callback``."""
        self._ensure_worker_started()
        job_id = f"sesjob-{uuid.uuid4().hex[:10]}"
        job = ConsolidationJob(
            job_id=job_id,
            kind="session",
            app_name=session.app_name,
            user_id=session.user_id,
            session=session,
        )
        try:
            self._queue.put_nowait(job)
            logger.info(
                "async_memory_job_enqueued",
                job_id=job_id,
                kind="session",
                session_id=session.id,
                queue_depth=self._queue.qsize(),
            )
        except asyncio.QueueFull:
            logger.warning(
                "async_memory_queue_full",
                job_id=job_id,
                session_id=session.id,
            )
        return job_id

    async def search_direct(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
        top_k: int = 5,
    ) -> SearchMemoryResponse:
        """Query the underlying semantic memory service directly."""
        response = await self._memory_service.search_memory(
            app_name=app_name,
            user_id=user_id,
            query=query,
        )
        return SearchMemoryResponse(memories=response.memories[:top_k])

    async def drain(self, timeout: float = 5.0) -> None:
        """Wait until all queued background consolidation jobs finish."""
        await asyncio.wait_for(self._queue.join(), timeout=timeout)

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Gracefully drain pending jobs and cancel the background worker task."""
        if self._worker_task is not None and not self._worker_task.done():
            try:
                await self.drain(timeout=timeout)
            finally:
                self._worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._worker_task
                self._worker_task = None

    async def _worker_loop(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._process_job(job)
                self._completed_jobs += 1
            except Exception as exc:  # pragma: no cover - defensive worker guard
                self._failed_jobs += 1
                logger.error(
                    "async_memory_job_failed",
                    job_id=job.job_id,
                    kind=job.kind,
                    error=str(exc),
                )
            finally:
                self._queue.task_done()

    async def _process_job(self, job: ConsolidationJob) -> None:
        if job.kind == "note":
            raw_text = str(job.payload.get("note_text", ""))
            redacted = self._redactor.redact_text(raw_text).redacted_text
            engagement_id = str(job.payload.get("engagement_id", ""))
            category = str(job.payload.get("category", "remediation_note"))
            formatted = f"[{engagement_id} | {category}] {redacted}"
            entry = MemoryEntry(
                id=job.job_id,
                author="delivery_governance_note",
                timestamp=datetime.now(UTC).isoformat(),
                content=types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=formatted)],
                ),
                custom_metadata={
                    "engagement_id": engagement_id,
                    "category": category,
                },
            )
            await self._memory_service.add_memory(
                app_name=job.app_name,
                user_id=job.user_id,
                memories=[entry],
            )
            logger.info(
                "async_memory_job_completed",
                job_id=job.job_id,
                kind="note",
                engagement_id=engagement_id,
            )
            return

        if job.kind == "session" and job.session is not None:
            await self._memory_service.add_session_to_memory(job.session)
            logger.info(
                "async_memory_job_completed",
                job_id=job.job_id,
                kind="session",
                session_id=job.session.id,
            )


_GLOBAL_CONSOLIDATOR: AsyncMemoryConsolidator | None = None


def get_memory_consolidator() -> AsyncMemoryConsolidator:
    """Return process-wide AsyncMemoryConsolidator singleton."""
    global _GLOBAL_CONSOLIDATOR
    if _GLOBAL_CONSOLIDATOR is None:
        _GLOBAL_CONSOLIDATOR = AsyncMemoryConsolidator()
    return _GLOBAL_CONSOLIDATOR


def set_memory_consolidator(consolidator: AsyncMemoryConsolidator | None) -> None:
    """Override the global consolidator (used by app factory and unit tests)."""
    global _GLOBAL_CONSOLIDATOR
    _GLOBAL_CONSOLIDATOR = consolidator
