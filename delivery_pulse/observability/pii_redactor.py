"""Dual-mode PII redaction pipeline (Google Cloud DLP + deterministic local engine).

Scrubs sensitive entities (emails, phone numbers, SSNs, credit cards, API keys,
Bearer tokens, IPv4 addresses) from strings and nested payloads before they are
written to structured logs, OpenTelemetry spans, or persistent memory stores.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from delivery_pulse.config import Settings, get_settings

# Ordered from most specific to more general to prevent partial overlaps.
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "REDACTED_API_KEY",
        re.compile(
            r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})\b",
        ),
    ),
    (
        "REDACTED_BEARER_TOKEN",
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"),
    ),
    (
        "REDACTED_EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "REDACTED_SSN",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    ),
    (
        "REDACTED_CREDIT_CARD",
        re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b"),
    ),
    (
        "REDACTED_PHONE",
        re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"),
    ),
    (
        "REDACTED_IPV4",
        re.compile(
            r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
            r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b",
        ),
    ),
)

_SENSITIVE_KEY_MARKERS = ("api_key", "secret", "token", "password", "authorization", "credential")


@dataclass(slots=True)
class RedactionReport:
    """Structured outcome of a PII redaction pass."""

    redacted_text: str
    redaction_counts: dict[str, int] = field(default_factory=dict)
    backend_used: str = "local_regex"

    @property
    def had_redactions(self) -> bool:
        return sum(self.redaction_counts.values()) > 0


class PIIRedactor:
    """Scrubs sensitive data via Google Cloud DLP (when configured) and regex rules."""

    DEFAULT_DLP_INFO_TYPES: tuple[str, ...] = (
        "EMAIL_ADDRESS",
        "PHONE_NUMBER",
        "US_SOCIAL_SECURITY_NUMBER",
        "CREDIT_CARD_NUMBER",
        "GCP_API_KEY",
        "IP_ADDRESS",
    )

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        dlp_client: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._dlp_client = dlp_client

    def redact_text(self, text: str) -> RedactionReport:
        """Redact sensitive entities in free text, returning both text and counts."""
        if not text:
            return RedactionReport(redacted_text=text, backend_used=self._settings.pii_backend)

        working = text
        counts: dict[str, int] = {}
        backend = "local_regex"

        if self._settings.pii_backend == "cloud_dlp" and self._settings.google_cloud_project:
            dlp_text, dlp_count = self._deidentify_with_cloud_dlp(working)
            working = dlp_text
            if dlp_count > 0:
                counts["CLOUD_DLP_DEIDENTIFIED"] = dlp_count
            backend = "cloud_dlp+local_regex"

        # Always apply local deterministic pass as defense-in-depth (e.g., API keys / Bearer tokens).
        for token_name, pattern in _PII_PATTERNS:
            replacement = f"[{token_name}]"
            working, n_subs = pattern.subn(replacement, working)
            if n_subs > 0:
                counts[token_name] = counts.get(token_name, 0) + n_subs

        return RedactionReport(
            redacted_text=working,
            redaction_counts=counts,
            backend_used=backend,
        )

    def redact_value(self, value: Any, *, key_name: str | None = None) -> Any:
        """Recursively redact PII across dicts, lists, tuples, and strings."""
        if key_name and any(marker in key_name.lower() for marker in _SENSITIVE_KEY_MARKERS):
            return "[REDACTED_SECRET_FIELD]"
        if isinstance(value, str):
            return self.redact_text(value).redacted_text
        if isinstance(value, dict):
            return {k: self.redact_value(v, key_name=str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value

    def _deidentify_with_cloud_dlp(self, text: str) -> tuple[str, int]:
        """De-identify text using Google Cloud Sensitive Data Protection (Cloud DLP)."""
        client = self._get_or_create_dlp_client()
        parent = f"projects/{self._settings.google_cloud_project}/locations/global"
        inspect_config: dict[str, Any] = {
            "info_types": [{"name": info_type} for info_type in self.DEFAULT_DLP_INFO_TYPES],
        }
        deidentify_config: dict[str, Any] = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {},
                        }
                    }
                ]
            }
        }
        response = client.deidentify_content(
            request={
                "parent": parent,
                "inspect_config": inspect_config,
                "deidentify_config": deidentify_config,
                "item": {"value": text},
            }
        )
        redacted = response.item.value
        summaries = getattr(getattr(response, "overview", None), "transformation_summaries", [])
        count = sum(
            getattr(result, "count", 0)
            for summary in summaries
            for result in getattr(summary, "results", [])
        )
        return redacted, int(count)

    def _get_or_create_dlp_client(self) -> Any:
        if self._dlp_client is None:
            try:
                dlp_v2 = importlib.import_module("google.cloud.dlp_v2")
            except ImportError as exc:
                raise RuntimeError(
                    "google-cloud-dlp is not installed. "
                    "Install optional GCP extras (`uv sync --extra gcp`) or set PII_BACKEND=local_regex."
                ) from exc
            self._dlp_client = dlp_v2.DlpServiceClient()
        return self._dlp_client


@lru_cache(maxsize=1)
def get_pii_redactor() -> PIIRedactor:
    """Return process-wide cached PIIRedactor."""
    return PIIRedactor()
