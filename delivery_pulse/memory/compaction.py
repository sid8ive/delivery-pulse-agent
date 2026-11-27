"""Context bloat management: ADK EventsCompactionConfig, ContextCacheConfig, and token guards.

Combines three complementary context-efficiency mechanisms:
1. ADK native ``EventsCompactionConfig`` (invocation-interval + token-threshold
   event compaction backed by the fast Gemini Flash-Lite summarizer).
2. ADK native ``ContextCacheConfig`` (Google Cloud Vertex AI / Gemini Context
   Caching for large static constitutions and governance handbooks).
3. Deterministic ``SlidingWindowContextCompactor`` invoked inside the
   ``before_model_callback`` guardrail to trim oversized tool payloads before
   context-window overflow can occur.
"""

from __future__ import annotations

from dataclasses import dataclass

from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models.google_llm import Gemini
from google.genai import types

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.observability.logging import get_logger

logger = get_logger("delivery_pulse.memory.compaction")


def build_events_compaction_config(settings: Settings | None = None) -> EventsCompactionConfig:
    """Create ADK ``EventsCompactionConfig`` using the fast Gemini Flash-Lite tier."""
    cfg = settings or get_settings()
    summarizer = LlmEventSummarizer(
        llm=Gemini(model=cfg.model_fast),
    )
    return EventsCompactionConfig(
        summarizer=summarizer,
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
        token_threshold=cfg.max_context_estimated_tokens,
        event_retention_size=max(2, cfg.compaction_overlap_size + 1),
    )


def build_context_cache_config(settings: Settings | None = None) -> ContextCacheConfig | None:
    """Create ADK ``ContextCacheConfig`` when Vertex AI / Gemini context caching is enabled."""
    cfg = settings or get_settings()
    if not cfg.enable_context_caching:
        return None
    return ContextCacheConfig(
        min_tokens=cfg.context_cache_min_tokens,
        ttl_seconds=cfg.context_cache_ttl_seconds,
        cache_intervals=10,
    )


@dataclass(slots=True)
class CompactionReport:
    """Metrics returned by a sliding-window context compaction pass."""

    estimated_tokens_before: int
    estimated_tokens_after: int
    compacted: bool
    dropped_message_count: int


class SlidingWindowContextCompactor:
    """Deterministic sliding-window token guard for LLM request histories.

    Estimates token usage across ``types.Content`` messages (approx. 4 chars per
    token) and, when exceeding ``max_tokens``, preserves the first anchor message
    plus the most recent ``keep_recent_messages`` turns while condensing older
    middle messages into a compact summary stub.
    """

    def __init__(
        self,
        *,
        max_tokens: int = 24_000,
        keep_recent_messages: int = 6,
    ) -> None:
        self._max_tokens = max_tokens
        self._keep_recent_messages = max(2, keep_recent_messages)

    @staticmethod
    def estimate_tokens(contents: list[types.Content]) -> int:
        total_chars = 0
        for content in contents:
            for part in content.parts or []:
                if getattr(part, "text", None):
                    total_chars += len(part.text or "")
                elif getattr(part, "function_response", None):
                    total_chars += len(str(part.function_response))
                elif getattr(part, "function_call", None):
                    total_chars += len(str(part.function_call))
        return max(1, total_chars // 4) if total_chars > 0 else 0

    def compact_if_needed(
        self,
        contents: list[types.Content],
    ) -> tuple[list[types.Content], CompactionReport]:
        """Compact middle turns when estimated tokens exceed ``max_tokens``."""
        before = self.estimate_tokens(contents)
        if before <= self._max_tokens or len(contents) <= self._keep_recent_messages + 1:
            return contents, CompactionReport(
                estimated_tokens_before=before,
                estimated_tokens_after=before,
                compacted=False,
                dropped_message_count=0,
            )

        head = contents[:1]
        tail = contents[-self._keep_recent_messages :]
        middle = contents[1 : -self._keep_recent_messages]

        digest_snippets: list[str] = []
        for idx, msg in enumerate(middle, start=1):
            role = msg.role or "unknown"
            texts = [
                (p.text or "").strip().replace("\n", " ")[:120]
                for p in (msg.parts or [])
                if getattr(p, "text", None)
            ]
            snippet = " ".join(texts) if texts else "[tool_call/response]"
            digest_snippets.append(f"Turn {idx} ({role}): {snippet}")

        summary_text = (
            "[SLIDING_WINDOW_COMPACTION_SUMMARY] Earlier conversation turns condensed "
            f"({len(middle)} messages compressed to stay within {self._max_tokens} token budget):\n"
            + "\n".join(digest_snippets[:12])
        )
        summary_msg = types.Content(
            role="user",
            parts=[types.Part.from_text(text=summary_text)],
        )
        compacted_contents = [*head, summary_msg, *tail]
        after = self.estimate_tokens(compacted_contents)

        logger.info(
            "sliding_window_compaction_applied",
            estimated_tokens_before=before,
            estimated_tokens_after=after,
            dropped_message_count=len(middle),
        )
        return compacted_contents, CompactionReport(
            estimated_tokens_before=before,
            estimated_tokens_after=after,
            compacted=True,
            dropped_message_count=len(middle),
        )
