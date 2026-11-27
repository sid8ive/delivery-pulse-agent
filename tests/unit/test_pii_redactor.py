"""Unit tests for dual-mode PII redaction (local regex + Cloud DLP mock)."""

from __future__ import annotations

from types import SimpleNamespace

from delivery_pulse.config import Settings
from delivery_pulse.observability.pii_redactor import PIIRedactor


def test_local_regex_redactor_scrubs_all_sensitive_entities() -> None:
    redactor = PIIRedactor(Settings(pii_backend="local_regex"))
    synthetic_key = "AIza" + "SySyntheticDemoKey1234567890"
    raw = (
        "Email alex.rivera@northstar-example.com or call (415) 555-0142. "
        "SSN 123-45-6789, card 4111-2222-3333-4444, IP 10.24.8.19, "
        f"token Bearer eyJhbGciOiJIUzI1NiJ9.abc.def and key {synthetic_key}."
    )
    report = redactor.redact_text(raw)
    assert report.had_redactions is True
    for forbidden in (
        "alex.rivera@northstar-example.com",
        "415",
        "123-45-6789",
        "4111-2222-3333-4444",
        "10.24.8.19",
        "eyJhbGciOiJIUzI1NiJ9",
        synthetic_key,
    ):
        assert forbidden not in report.redacted_text

    assert "[REDACTED_EMAIL]" in report.redacted_text
    assert "[REDACTED_SSN]" in report.redacted_text
    assert "[REDACTED_API_KEY]" in report.redacted_text
    assert "[REDACTED_BEARER_TOKEN]" in report.redacted_text


def test_recursive_dict_redaction_masks_sensitive_keys() -> None:
    redactor = PIIRedactor(Settings(pii_backend="local_regex"))
    payload = {
        "api_key": "super-secret-value",
        "nested": {"contact": "maya@example.org", "authorization": "Bearer xyz"},
        "safe_count": 42,
    }
    cleaned = redactor.redact_value(payload)
    assert cleaned["api_key"] == "[REDACTED_SECRET_FIELD]"
    assert cleaned["nested"]["authorization"] == "[REDACTED_SECRET_FIELD]"
    assert cleaned["nested"]["contact"] == "[REDACTED_EMAIL]"
    assert cleaned["safe_count"] == 42


def test_cloud_dlp_backend_invokes_dlp_client_when_configured() -> None:
    class FakeDlpClient:
        def __init__(self) -> None:
            self.requests: list[dict[str, object]] = []

        def deidentify_content(self, *, request: dict[str, object]) -> object:
            self.requests.append(request)
            return SimpleNamespace(
                item=SimpleNamespace(value="Reach [EMAIL_ADDRESS] for review"),
                overview=SimpleNamespace(
                    transformation_summaries=[SimpleNamespace(results=[SimpleNamespace(count=1)])]
                ),
            )

    fake_dlp = FakeDlpClient()
    redactor = PIIRedactor(
        Settings(pii_backend="cloud_dlp", google_cloud_project="synthetic-demo-proj"),
        dlp_client=fake_dlp,
    )
    report = redactor.redact_text("Reach ops@example.com for review")
    assert report.backend_used == "cloud_dlp+local_regex"
    assert "[EMAIL_ADDRESS]" in report.redacted_text
    assert len(fake_dlp.requests) == 1
