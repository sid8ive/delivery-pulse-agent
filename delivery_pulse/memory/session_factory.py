"""Persistent session service factory supporting SQLite, Cloud SQL PostgreSQL, and Vertex AI."""

from __future__ import annotations

from pathlib import Path

from google.adk.sessions import (
    BaseSessionService,
    DatabaseSessionService,
    InMemorySessionService,
    VertexAiSessionService,
)

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.observability.logging import get_logger

logger = get_logger("delivery_pulse.memory.session_factory")


def _ensure_sqlite_parent_dir(db_url: str) -> None:
    """Create parent directory for local file-based SQLite session databases."""
    prefix = "sqlite+aiosqlite:///"
    if db_url.startswith(prefix):
        raw_path = db_url[len(prefix) :]
        if raw_path and raw_path != ":memory:":
            Path(raw_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def create_session_service(settings: Settings | None = None) -> BaseSessionService:
    """Instantiate the configured ADK persistent session service.

    - ``sqlite`` / ``postgres``: Uses ADK's ``DatabaseSessionService`` for
      durable, multi-turn SQL persistence across restarts.
    - ``vertex_ai``: Connects to managed Vertex AI Agent Engine Sessions.
    - ``in_memory``: Lightweight ephemeral store for isolated unit tests.
    """
    cfg = settings or get_settings()

    if cfg.session_backend == "in_memory":
        logger.info("session_service_initialized", backend="in_memory")
        return InMemorySessionService()

    if cfg.session_backend == "vertex_ai":
        if not cfg.google_cloud_project or not cfg.vertex_agent_engine_id:
            raise ValueError(
                "GOOGLE_CLOUD_PROJECT and VERTEX_AGENT_ENGINE_ID must be set "
                "when SESSION_BACKEND=vertex_ai."
            )
        logger.info(
            "session_service_initialized",
            backend="vertex_ai",
            location=cfg.google_cloud_location,
        )
        return VertexAiSessionService(
            project=cfg.google_cloud_project,
            location=cfg.google_cloud_location,
            agent_engine_id=cfg.vertex_agent_engine_id,
        )

    _ensure_sqlite_parent_dir(cfg.session_db_url)
    logger.info(
        "session_service_initialized",
        backend=cfg.session_backend,
        db_scheme=cfg.session_db_url.split("://", 1)[0],
    )
    return DatabaseSessionService(db_url=cfg.session_db_url)
