"""Persistent sessions, semantic vector memory, async consolidation, and context compaction."""

from delivery_pulse.memory.async_consolidator import (
    AsyncMemoryConsolidator,
    get_memory_consolidator,
    set_memory_consolidator,
)
from delivery_pulse.memory.compaction import (
    CompactionReport,
    SlidingWindowContextCompactor,
    build_context_cache_config,
    build_events_compaction_config,
)
from delivery_pulse.memory.session_factory import create_session_service
from delivery_pulse.memory.vector_memory import (
    PersistentVectorMemoryService,
    compute_text_embedding,
    cosine_similarity,
    create_memory_service,
)

__all__ = [
    "AsyncMemoryConsolidator",
    "CompactionReport",
    "PersistentVectorMemoryService",
    "SlidingWindowContextCompactor",
    "build_context_cache_config",
    "build_events_compaction_config",
    "compute_text_embedding",
    "cosine_similarity",
    "create_memory_service",
    "create_session_service",
    "get_memory_consolidator",
    "set_memory_consolidator",
]
