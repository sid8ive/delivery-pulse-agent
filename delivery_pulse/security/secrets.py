"""Secure secret resolution with Google Cloud Secret Manager and env fallback.

No API keys, tokens, or webhook URLs are ever hardcoded in source code.
In production (`SECRET_BACKEND=gcp_secret_manager`), secrets are fetched over
IAM / Workload Identity from Google Cloud Secret Manager and cached in memory
with a bounded TTL. All returned values are wrapped in ``pydantic.SecretStr``
to prevent accidental exposure in logs or tracebacks.
"""

from __future__ import annotations

import importlib
import os
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from pydantic import SecretStr

from delivery_pulse.config import Settings, get_settings


@dataclass(slots=True)
class _CachedSecret:
    value: SecretStr
    expires_at: float


class SecretProvider:
    """Retrieves secrets from Google Cloud Secret Manager or environment variables."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        ttl_seconds: float = 300.0,
        gcp_client: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._ttl_seconds = ttl_seconds
        self._gcp_client = gcp_client
        self._cache: dict[str, _CachedSecret] = {}

    def get_secret(
        self,
        secret_name: str,
        *,
        env_var: str | None = None,
        version: str = "latest",
        required: bool = False,
    ) -> SecretStr | None:
        """Fetch a secret by logical name, honoring TTL cache and configured backend.

        Args:
            secret_name: Secret Manager secret ID (e.g., ``delivery-pulse-mcp-token``).
            env_var: Optional environment variable fallback name for local development.
            version: Secret Manager version selector (defaults to ``latest``).
            required: If True, raises ``RuntimeError`` when the secret cannot be resolved.
        """
        cache_key = f"{secret_name}:{version}"
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached is not None and cached.expires_at > now:
            return cached.value

        resolved: SecretStr | None = None
        if self._settings.secret_backend == "gcp_secret_manager":
            resolved = self._fetch_from_gcp_secret_manager(secret_name, version=version)

        if resolved is None:
            lookup_env = env_var or secret_name.upper().replace("-", "_")
            raw_env_value = os.environ.get(lookup_env)
            if raw_env_value:
                resolved = SecretStr(raw_env_value)

        if resolved is None:
            if required:
                raise RuntimeError(
                    f"Required secret '{secret_name}' is not available in backend "
                    f"'{self._settings.secret_backend}' or environment."
                )
            return None

        self._cache[cache_key] = _CachedSecret(
            value=resolved,
            expires_at=now + self._ttl_seconds,
        )
        return resolved

    def clear_cache(self) -> None:
        """Invalidate all cached secrets (useful after secret rotation or in tests)."""
        self._cache.clear()

    def _fetch_from_gcp_secret_manager(
        self,
        secret_name: str,
        *,
        version: str = "latest",
    ) -> SecretStr | None:
        project_id = self._settings.google_cloud_project
        if not project_id:
            raise RuntimeError(
                "GOOGLE_CLOUD_PROJECT must be set when SECRET_BACKEND=gcp_secret_manager."
            )
        client = self._get_or_create_gcp_client()
        resource_name = f"projects/{project_id}/secrets/{secret_name}/versions/{version}"
        response = client.access_secret_version(request={"name": resource_name})
        payload = response.payload.data.decode("utf-8").strip()
        return SecretStr(payload) if payload else None

    def _get_or_create_gcp_client(self) -> Any:
        if self._gcp_client is None:
            try:
                secretmanager = importlib.import_module("google.cloud.secretmanager")
            except ImportError as exc:
                raise RuntimeError(
                    "google-cloud-secret-manager is not installed. "
                    "Install optional GCP extras: `uv sync --extra gcp`."
                ) from exc
            self._gcp_client = secretmanager.SecretManagerServiceClient()
        return self._gcp_client


@lru_cache(maxsize=1)
def get_secret_provider() -> SecretProvider:
    """Return cached application-wide SecretProvider."""
    return SecretProvider()
