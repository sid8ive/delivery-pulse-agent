"""Unit tests for SecretProvider (Google Cloud Secret Manager + env fallback)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from delivery_pulse.config import Settings
from delivery_pulse.security.secrets import SecretProvider


def test_secret_provider_reads_from_env_and_masks_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNTHETIC_DEMO_TOKEN", "top-secret-demo-token")
    provider = SecretProvider(Settings(secret_backend="env"))

    secret = provider.get_secret("synthetic-demo-token", env_var="SYNTHETIC_DEMO_TOKEN")
    assert secret is not None
    assert secret.get_secret_value() == "top-secret-demo-token"
    assert "top-secret-demo-token" not in repr(secret)


def test_secret_provider_fetches_and_caches_from_gcp_secret_manager() -> None:
    class FakeSecretManagerClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def access_secret_version(self, *, request: dict[str, str]) -> object:
            self.calls.append(request["name"])
            return SimpleNamespace(payload=SimpleNamespace(data=b"gcp-managed-secret-val\n"))

    fake_client = FakeSecretManagerClient()
    provider = SecretProvider(
        Settings(secret_backend="gcp_secret_manager", google_cloud_project="demo-gcp-proj"),
        gcp_client=fake_client,
    )

    first = provider.get_secret("delivery-pulse-mcp-token", required=True)
    second = provider.get_secret("delivery-pulse-mcp-token", required=True)
    assert first is not None and second is not None
    assert first.get_secret_value() == "gcp-managed-secret-val"
    assert len(fake_client.calls) == 1
    assert (
        fake_client.calls[0]
        == "projects/demo-gcp-proj/secrets/delivery-pulse-mcp-token/versions/latest"
    )


def test_secret_provider_raises_when_required_secret_missing() -> None:
    provider = SecretProvider(Settings(secret_backend="env"))
    with pytest.raises(RuntimeError, match="Required secret"):
        provider.get_secret("nonexistent-secret-xyz", required=True)
