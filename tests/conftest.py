"""Shared pytest fixtures for isolated unit, integration, and eval tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from delivery_pulse.config import Settings, reset_settings_cache
from delivery_pulse.observability.logging import configure_logging


@dataclass
class FakeToolConfirmation:
    """Test double mimicking ADK's ToolConfirmation object."""

    confirmed: bool
    hint: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class FakeEventActions:
    """Test double mimicking ADK's EventActions."""

    escalate: bool = False


class FakeToolContext:
    """Lightweight ADK ToolContext test double supporting state, actions, and HITL confirmation."""

    def __init__(
        self,
        *,
        state: dict[str, Any] | None = None,
        tool_confirmation: FakeToolConfirmation | None = None,
        function_call_id: str = "fc-test-001",
        agent_name: str = "delivery_pulse_coordinator",
    ) -> None:
        self.state: dict[str, Any] = state if state is not None else {}
        self.tool_confirmation = tool_confirmation
        self.actions = FakeEventActions()
        self.function_call_id = function_call_id
        self.agent_name = agent_name
        self.confirmation_requests: list[dict[str, Any]] = []

    def request_confirmation(
        self,
        *,
        hint: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.confirmation_requests.append({"hint": hint, "payload": payload or {}})


@pytest.fixture(autouse=True)
def _isolated_test_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Ensure every test runs cleanly offline with isolated SQLite temp paths."""
    reset_settings_cache()
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("OTEL_EXPORTER", "in_memory")
    monkeypatch.setenv("PII_BACKEND", "local_regex")
    monkeypatch.setenv("SECRET_BACKEND", "env")
    monkeypatch.setenv("SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("SESSION_DB_URL", f"sqlite+aiosqlite:///{tmp_path / 'sessions.db'}")
    monkeypatch.setenv("MEMORY_BACKEND", "sqlite_vector")
    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "memory.db"))
    configure_logging(Settings(), force=True)
    yield
    reset_settings_cache()


@pytest.fixture
def fake_tool_context() -> FakeToolContext:
    return FakeToolContext()
