"""Persistent SQLite-backed Semantic Vector Memory Service + Vertex AI Memory Bank factory.

Implements ADK's ``BaseMemoryService`` with:
1. Durable SQLite storage (persists across process restarts without external servers).
2. Deterministic hashed bag-of-ngrams + cosine similarity vector embeddings so
   semantic memory retrieval works offline in tests AND locally without API keys.
3. Mandatory PII redaction via ``PIIRedactor`` BEFORE any text is written to disk.
4. One-line production switch to ``VertexAiMemoryBankService`` when
   ``MEMORY_BACKEND=vertex_memory_bank`` on Google Cloud.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.adk.events.event import Event
from google.adk.memory import (
    BaseMemoryService,
    InMemoryMemoryService,
    VertexAiMemoryBankService,
)
from google.adk.memory.base_memory_service import SearchMemoryResponse
from google.adk.memory.memory_entry import MemoryEntry
from google.adk.sessions.session import Session
from google.genai import types
from typing_extensions import override

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.observability.logging import get_logger
from delivery_pulse.observability.pii_redactor import PIIRedactor, get_pii_redactor

logger = get_logger("delivery_pulse.memory.vector_store")

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-_]{1,}")
_VECTOR_DIM = 128


def compute_text_embedding(text: str, dim: int = _VECTOR_DIM) -> list[float]:
    """Compute a deterministic L2-normalized semantic feature vector over word & char n-grams."""
    vec = [0.0] * dim
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return vec

    features: list[str] = list(tokens)
    # Add word bigrams and 3-char subword shingles for fuzzy semantic matching.
    for i in range(len(tokens) - 1):
        features.append(f"{tokens[i]}::{tokens[i + 1]}")
    for tok in tokens:
        if len(tok) >= 4:
            for j in range(len(tok) - 2):
                features.append(f"#{tok[j : j + 3]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two L2-normalized vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    return float(sum(x * y for x, y in zip(a, b, strict=True)))


class PersistentVectorMemoryService(BaseMemoryService):
    """Persistent SQLite semantic vector store implementing ADK ``BaseMemoryService``."""

    def __init__(
        self,
        db_path: str | Path = "./data/delivery_pulse_memory.db",
        *,
        redactor: PIIRedactor | None = None,
        min_similarity: float = 0.08,
    ) -> None:
        self._db_path = Path(db_path).expanduser()
        if str(db_path) != ":memory:":
            self._db_path.resolve().parent.mkdir(parents=True, exist_ok=True)
        self._redactor = redactor or get_pii_redactor()
        self._min_similarity = min_similarity
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_entries (
                    id TEXT PRIMARY KEY,
                    app_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    author TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    content_text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_memory_app_user
                ON memory_entries (app_name, user_id)
                """
            )

    @staticmethod
    def _extract_text_from_content(content: types.Content | None) -> str:
        if content is None or not content.parts:
            return ""
        parts: list[str] = []
        for part in content.parts:
            text = part.text
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        return " ".join(parts)

    def _insert_entries_sync(
        self,
        *,
        app_name: str,
        user_id: str,
        entries: Sequence[tuple[str, str, str, str, dict[str, Any]]],
    ) -> int:
        if not entries:
            return 0
        inserted = 0
        with contextlib.closing(self._connect()) as conn, conn:
            for entry_id, author, timestamp, raw_text, metadata in entries:
                scrubbed = self._redactor.redact_text(raw_text).redacted_text.strip()
                if not scrubbed:
                    continue
                scrubbed_meta = self._redactor.redact_value(metadata)
                embedding = compute_text_embedding(scrubbed)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO memory_entries
                    (id, app_name, user_id, author, timestamp, content_text, embedding_json, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry_id,
                        app_name,
                        user_id,
                        author,
                        timestamp,
                        scrubbed,
                        json.dumps(embedding),
                        json.dumps(scrubbed_meta),
                    ),
                )
                inserted += 1
        return inserted

    @override
    async def add_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        memories: Sequence[MemoryEntry],
        custom_metadata: Mapping[str, object] | None = None,
    ) -> None:
        rows: list[tuple[str, str, str, str, dict[str, Any]]] = []
        now_iso = datetime.now(UTC).isoformat()
        for mem in memories:
            text = self._extract_text_from_content(mem.content)
            if not text:
                continue
            merged_meta: dict[str, Any] = dict(custom_metadata or {})
            merged_meta.update(mem.custom_metadata or {})
            rows.append(
                (
                    mem.id or f"mem-{uuid.uuid4().hex[:12]}",
                    mem.author or "delivery_pulse",
                    mem.timestamp or now_iso,
                    text,
                    merged_meta,
                )
            )
        inserted = await asyncio.to_thread(
            self._insert_entries_sync,
            app_name=app_name,
            user_id=user_id,
            entries=rows,
        )
        logger.info(
            "vector_memory_stored",
            app_name=app_name,
            user_id=user_id,
            inserted_count=inserted,
        )

    @override
    async def add_events_to_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        events: Sequence[Event],
        session_id: str | None = None,
        custom_metadata: Mapping[str, object] | None = None,
    ) -> None:
        memories: list[MemoryEntry] = []
        for event in events:
            text = self._extract_text_from_content(event.content)
            if len(text) < 12:
                continue
            ts = (
                datetime.fromtimestamp(event.timestamp, tz=UTC).isoformat()
                if getattr(event, "timestamp", None)
                else datetime.now(UTC).isoformat()
            )
            meta = dict(custom_metadata or {})
            if session_id:
                meta["session_id"] = session_id
            memories.append(
                MemoryEntry(
                    id=f"evt-{event.id}" if getattr(event, "id", None) else None,
                    content=types.Content(role="user", parts=[types.Part.from_text(text=text)]),
                    author=getattr(event, "author", "agent") or "agent",
                    timestamp=ts,
                    custom_metadata=meta,
                )
            )
        await self.add_memory(app_name=app_name, user_id=user_id, memories=memories)

    @override
    async def add_session_to_memory(self, session: Session) -> None:
        await self.add_events_to_memory(
            app_name=session.app_name,
            user_id=session.user_id,
            events=session.events,
            session_id=session.id,
        )

    def _search_sync(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
        top_k: int = 8,
    ) -> list[MemoryEntry]:
        query_vec = compute_text_embedding(query)
        query_tokens = set(_TOKEN_RE.findall(query.lower()))

        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, author, timestamp, content_text, embedding_json, metadata_json
                FROM memory_entries
                WHERE app_name = ? AND user_id = ?
                ORDER BY timestamp DESC
                """,
                (app_name, user_id),
            ).fetchall()

        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            stored_vec = json.loads(row["embedding_json"])
            vec_score = cosine_similarity(query_vec, stored_vec)
            row_tokens = set(_TOKEN_RE.findall(row["content_text"].lower()))
            lexical_overlap = (
                len(query_tokens & row_tokens) / max(1, len(query_tokens)) if query_tokens else 0.0
            )
            blended_score = 0.7 * vec_score + 0.3 * lexical_overlap
            if blended_score >= self._min_similarity:
                scored.append((blended_score, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[MemoryEntry] = []
        for score, row in scored[:top_k]:
            meta = json.loads(row["metadata_json"])
            meta["similarity_score"] = round(score, 4)
            results.append(
                MemoryEntry(
                    id=row["id"],
                    author=row["author"],
                    timestamp=row["timestamp"],
                    content=types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=row["content_text"])],
                    ),
                    custom_metadata=meta,
                )
            )
        return results

    @override
    async def search_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
    ) -> SearchMemoryResponse:
        memories = await asyncio.to_thread(
            self._search_sync,
            app_name=app_name,
            user_id=user_id,
            query=query,
        )
        return SearchMemoryResponse(memories=memories)

    def _delete_sync(self, *, app_name: str, user_id: str, memory_id: str | None) -> int:
        with contextlib.closing(self._connect()) as conn, conn:
            if memory_id:
                cur = conn.execute(
                    "DELETE FROM memory_entries WHERE app_name = ? AND user_id = ? AND id = ?",
                    (app_name, user_id, memory_id),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM memory_entries WHERE app_name = ? AND user_id = ?",
                    (app_name, user_id),
                )
            return cur.rowcount

    @override
    async def delete_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        memory_id: str | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._delete_sync,
            app_name=app_name,
            user_id=user_id,
            memory_id=memory_id,
        )


def create_memory_service(settings: Settings | None = None) -> BaseMemoryService:
    """Instantiate the configured persistent long-term semantic memory service."""
    cfg = settings or get_settings()

    if cfg.memory_backend == "in_memory":
        logger.info("memory_service_initialized", backend="in_memory")
        return InMemoryMemoryService()

    if cfg.memory_backend == "vertex_memory_bank":
        if not cfg.google_cloud_project or not cfg.vertex_agent_engine_id:
            raise ValueError(
                "GOOGLE_CLOUD_PROJECT and VERTEX_AGENT_ENGINE_ID must be set "
                "when MEMORY_BACKEND=vertex_memory_bank."
            )
        logger.info(
            "memory_service_initialized",
            backend="vertex_memory_bank",
            location=cfg.google_cloud_location,
        )
        return VertexAiMemoryBankService(
            project=cfg.google_cloud_project,
            location=cfg.google_cloud_location,
            agent_engine_id=cfg.vertex_agent_engine_id,
        )

    logger.info(
        "memory_service_initialized",
        backend="sqlite_vector",
        db_path=cfg.memory_db_path,
    )
    return PersistentVectorMemoryService(db_path=cfg.memory_db_path)
