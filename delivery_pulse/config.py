"""Application configuration with strict Pydantic validation and SecretStr hygiene.

All sensitive credentials use ``SecretStr`` so values are masked in logs, reprs,
and stack traces. In production, secrets are retrieved via Google Cloud Secret
Manager through :mod:`delivery_pulse.security.secrets`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime environment
    app_name: str = Field(default="delivery_pulse", description="ADK application name.")
    app_env: Literal["development", "staging", "production", "test"] = Field(
        default="development",
        description="Deployment environment tier.",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO")
    log_format: Literal["json", "console"] = Field(default="json")

    # Gemini / Vertex AI provider settings
    google_genai_use_vertexai: bool = Field(default=True)
    google_cloud_project: str = Field(default="")
    google_cloud_location: str = Field(default="us-central1")
    google_api_key: SecretStr | None = Field(default=None)

    # Strategic model routing tiers
    model_fast: str = Field(
        default="gemini-flash-lite-latest",
        description="Low-latency model for parallel data gathering, compaction, and lookups.",
    )
    model_balanced: str = Field(
        default="gemini-flash-latest",
        description="Balanced model for routing, coordination, and deterministic rule synthesis.",
    )
    model_reasoning: str = Field(
        default="gemini-pro-latest",
        description="High-reasoning model for remediation strategy and governance self-critique.",
    )
    enable_dynamic_model_routing: bool = Field(
        default=True,
        description="Dynamically escalate critical/complex turns to the reasoning model.",
    )

    # Persistent session & semantic memory configuration
    session_backend: Literal["sqlite", "postgres", "vertex_ai", "in_memory"] = Field(
        default="sqlite",
        description="Backing store for ADK session state persistence.",
    )
    session_db_url: str = Field(
        default="sqlite+aiosqlite:///./data/delivery_pulse_sessions.db",
        description="SQLAlchemy async URL for DatabaseSessionService.",
    )
    memory_backend: Literal["sqlite_vector", "vertex_memory_bank", "in_memory"] = Field(
        default="sqlite_vector",
        description="Long-term semantic memory backend.",
    )
    memory_db_path: str = Field(
        default="./data/delivery_pulse_memory.db",
        description="File path for persistent SQLite vector memory index.",
    )
    vertex_agent_engine_id: str = Field(
        default="",
        description="Vertex AI Agent Engine resource ID when using vertex_ai / vertex_memory_bank.",
    )
    enable_async_memory_consolidation: bool = Field(
        default=True,
        description="Run memory extraction and storage asynchronously in background tasks.",
    )

    # Context compaction & caching
    compaction_interval: int = Field(
        default=4,
        ge=1,
        le=50,
        description="Number of invocation turns between ADK EventsCompactionConfig runs.",
    )
    compaction_overlap_size: int = Field(
        default=1,
        ge=0,
        le=10,
        description="Number of recent events preserved verbatim across compaction boundaries.",
    )
    max_context_estimated_tokens: int = Field(
        default=24000,
        ge=2048,
        description="Sliding-window token ceiling enforced by context guard plugin.",
    )
    enable_context_caching: bool = Field(
        default=False,
        description="Enable ADK ContextCacheConfig on supported Vertex AI / Gemini models.",
    )
    context_cache_min_tokens: int = Field(default=2048, ge=512)
    context_cache_ttl_seconds: int = Field(default=1800, ge=60)

    # Guardrails, PII redaction, and secret management
    pii_backend: Literal["local_regex", "cloud_dlp"] = Field(default="local_regex")
    secret_backend: Literal["env", "gcp_secret_manager"] = Field(default="env")
    enable_model_armor: bool = Field(default=False)
    model_armor_template_id: str = Field(default="")
    escalation_webhook_secret_name: str = Field(default="delivery-pulse-escalation-webhook")
    psa_mcp_auth_token_secret_name: str = Field(default="delivery-pulse-mcp-token")
    psa_mcp_auth_token: SecretStr | None = Field(default=None)

    # Observability & OpenTelemetry
    otel_exporter: Literal["console", "otlp", "cloud_trace", "in_memory", "none"] = Field(
        default="console",
    )
    otel_exporter_otlp_endpoint: str = Field(default="http://localhost:4318/v1/traces")
    otel_service_name: str = Field(default="delivery-pulse-agent")

    # Optional external PSA MCP server integration
    enable_mcp_toolset: bool = Field(default=False)
    psa_mcp_server_url: str = Field(default="http://localhost:8081/mcp")
    psa_mcp_transport: Literal["streamable_http", "stdio"] = Field(default="streamable_http")

    # HTTP / A2A server configuration
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8080, ge=1, le=65535)
    public_base_url: str = Field(default="http://localhost:8080")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached settings (primarily for isolated test runs)."""
    get_settings.cache_clear()
