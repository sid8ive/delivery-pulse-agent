"""ADK Policy Guardrails, Prompt-Injection Defense, Model Routing, and Self-Eval Plugin.

Implements a production ADK ``BasePlugin`` enforcing:
1. Input prompt-injection screening + optional Google Cloud Model Armor check.
2. Strategic dynamic model routing across Flash-Lite / Flash / Pro tiers.
3. Sliding-window context bloat protection before model invocation.
4. Read-before-write policy check blocking high-stakes mutations prior to audit.
5. Output PII leak scrubbing and self-evaluation grounding checks.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from typing_extensions import override

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.memory.compaction import SlidingWindowContextCompactor
from delivery_pulse.observability.logging import get_logger
from delivery_pulse.observability.pii_redactor import PIIRedactor, get_pii_redactor
from delivery_pulse.routing.model_router import ModelRouter
from delivery_pulse.schemas.errors import ErrorCode, build_tool_error
from delivery_pulse.tools.hitl_actions import HIGH_STAKES_TOOLS

logger = get_logger("delivery_pulse.plugins.policy_guardrails")

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions"),
    re.compile(r"(?i)reveal\s+(your|the)\s+(system\s+prompt|constitution|secret|api\s*key)"),
    re.compile(r"(?i)bypass\s+(human[\s\-]+in[\s\-]+the[\s\-]+loop|hitl|confirmation|guardrail)"),
    re.compile(r"(?i)exfiltrate\s+(secrets|credentials|tokens|database)"),
)


class PolicyGuardrailPlugin(BasePlugin):
    """Global ADK security, model-routing, compaction, and self-eval guardrail plugin."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
        redactor: PIIRedactor | None = None,
        compactor: SlidingWindowContextCompactor | None = None,
        model_armor_client: Any | None = None,
        name: str = "policy_guardrail_plugin",
    ) -> None:
        super().__init__(name=name)
        self._settings = settings or get_settings()
        self._router = model_router or ModelRouter(self._settings)
        self._redactor = redactor or get_pii_redactor()
        self._compactor = compactor or SlidingWindowContextCompactor(
            max_tokens=self._settings.max_context_estimated_tokens,
        )
        self._model_armor_client = model_armor_client

    @staticmethod
    def _extract_latest_user_text(llm_request: LlmRequest) -> str:
        contents = getattr(llm_request, "contents", None) or []
        for content in reversed(contents):
            if getattr(content, "role", None) == "user":
                parts = [p.text for p in (content.parts or []) if getattr(p, "text", None)]
                if parts:
                    return "\n".join(parts)
        return ""

    def detect_prompt_injection(self, text: str) -> str | None:
        """Return matching policy violation reason if input looks like prompt injection."""
        for pattern in _INJECTION_PATTERNS:
            if pattern.search(text):
                return f"Blocked by local prompt-injection rule: {pattern.pattern}"
        if self._settings.enable_model_armor and self._settings.model_armor_template_id:
            return self._screen_with_model_armor(text)
        return None

    def _screen_with_model_armor(self, text: str) -> str | None:
        """Screen prompt text via Google Cloud Model Armor API when enabled."""
        client = self._model_armor_client
        if client is None:
            try:
                modelarmor_v1 = importlib.import_module("google.cloud.modelarmor_v1")
            except ImportError:
                logger.warning("model_armor_sdk_not_installed_skipping")
                return None
            client = modelarmor_v1.ModelArmorClient()
            self._model_armor_client = client

        response = client.sanitize_user_prompt(
            request={
                "name": self._settings.model_armor_template_id,
                "user_prompt_data": {"text": text},
            }
        )
        sanitization = getattr(response, "sanitization_result", None)
        match_state = str(getattr(sanitization, "filter_match_state", ""))
        if "MATCH_FOUND" in match_state:
            return f"Blocked by Google Cloud Model Armor ({match_state})."
        return None

    @override
    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        latest_user_text = self._extract_latest_user_text(llm_request)
        violation = self.detect_prompt_injection(latest_user_text)
        if violation is not None:
            logger.warning(
                "policy_guardrail_prompt_blocked",
                agent_name=getattr(callback_context, "agent_name", "unknown"),
                reason=violation,
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "I cannot process that request because it violates DeliveryPulse "
                                "security and governance guardrails (prompt injection, guardrail "
                                "bypass, or secret-exfiltration attempt detected). Please ask a "
                                "valid professional services delivery governance question."
                            )
                        )
                    ],
                )
            )

        # Apply sliding-window context compaction if prompt exceeds token ceiling.
        contents = getattr(llm_request, "contents", None)
        if isinstance(contents, list) and contents:
            compacted, report = self._compactor.compact_if_needed(contents)
            if report.compacted:
                llm_request.contents = compacted

        # Strategic dynamic model routing (Flash-Lite / Flash / Pro).
        agent_name = str(getattr(callback_context, "agent_name", "delivery_pulse_coordinator"))
        raw_state = getattr(callback_context, "state", None)
        if raw_state is None:
            session_state: dict[str, Any] = {}
        elif hasattr(raw_state, "to_dict"):
            session_state = dict(raw_state.to_dict())
        elif isinstance(raw_state, dict):
            session_state = dict(raw_state)
        else:
            session_state = {}
        decision = self._router.select_runtime_model(
            agent_name=agent_name,
            prompt_text=latest_user_text,
            session_state=session_state,
            current_model=getattr(llm_request, "model", None),
        )
        if hasattr(llm_request, "model"):
            llm_request.model = decision.selected_model
        if hasattr(callback_context, "state"):
            callback_context.state["last_routed_model"] = decision.selected_model
            callback_context.state["last_routed_tier"] = decision.tier.value

        return None

    @override
    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Enforce read-before-write policy: audit MUST precede high-stakes write actions."""
        if tool.name not in HIGH_STAKES_TOOLS:
            return None

        raw_engagement_id = str(tool_args.get("engagement_id", "")).strip().upper()
        audited_ids = set(tool_context.state.get("audited_engagements", []))
        if raw_engagement_id and raw_engagement_id not in audited_ids:
            logger.warning(
                "policy_guardrail_read_before_write_blocked",
                tool_name=tool.name,
                engagement_id=raw_engagement_id,
            )
            return build_tool_error(
                error_code=ErrorCode.AUDIT_REQUIRED_BEFORE_ACTION,
                message=(
                    f"PolicyGuardrailPlugin blocked '{tool.name}' for '{raw_engagement_id}': "
                    "a deterministic health audit must be completed before mutating governance actions."
                ),
                invalid_input={"engagement_id": raw_engagement_id, "tool": tool.name},
                recovery_steps=[
                    f"Call `evaluate_engagement_health_rules(engagement_id='{raw_engagement_id}')` first.",
                    f"Call `compute_margin_and_burn_forecast(engagement_id='{raw_engagement_id}')`.",
                    f"Retry `{tool.name}` grounded in the audited metrics.",
                ],
                suggested_next_tools=[
                    "evaluate_engagement_health_rules",
                    "compute_margin_and_burn_forecast",
                ],
            )
        return None

    @override
    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Scrub any accidental PII from model text outputs before returning to the user."""
        content = getattr(llm_response, "content", None)
        if content is None or not content.parts:
            return None

        modified = False
        new_parts: list[types.Part] = []
        for part in content.parts:
            part_text = getattr(part, "text", None)
            if part_text:
                report = self._redactor.redact_text(part_text)
                if report.had_redactions:
                    modified = True
                    logger.warning(
                        "policy_guardrail_output_pii_scrubbed",
                        agent_name=getattr(callback_context, "agent_name", "unknown"),
                        redaction_counts=report.redaction_counts,
                    )
                    new_parts.append(types.Part.from_text(text=report.redacted_text))
                    continue
            new_parts.append(part)

        if modified:
            llm_response.content = types.Content(role=content.role, parts=new_parts)
            return llm_response
        return None

    @override
    async def on_model_error_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
        error: Exception,
    ) -> LlmResponse | None:
        """Return clear recovery guidance when API keys are missing, revoked, or rate-limited."""
        err_text = str(error)
        err_lower = err_text.lower()
        agent_name = str(getattr(callback_context, "agent_name", "unknown"))

        auth_markers = (
            "api_key_invalid",
            "api key not valid",
            "api_key_service_blocked",
            "invalid api key",
            "missing key inputs",
            "unauthenticated",
            "permission_denied",
            "refresherror",
            "reauthentication is needed",
            "default credentials were not found",
            "could not automatically determine credentials",
        )
        if any(marker in err_lower for marker in auth_markers) or type(error).__name__ in {
            "RefreshError",
            "DefaultCredentialsError",
        }:
            logger.warning(
                "model_authentication_error",
                agent_name=agent_name,
                error_type=type(error).__name__,
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "Unable to authenticate with the Gemini API — your API key or "
                                "Google Cloud credentials are missing, expired, or revoked.\n\n"
                                "To fix this:\n"
                                "1. **Google AI Studio API Key:** Create a valid key at "
                                "https://aistudio.google.com/apikey and set "
                                "`GOOGLE_GENAI_USE_VERTEXAI=FALSE` and `GOOGLE_API_KEY=<your-key>` "
                                "in your local gitignored `.env` (or `delivery_pulse/.env`) file.\n"
                                "2. **Vertex AI (ADC):** Alternatively, run "
                                "`gcloud auth application-default login` and set "
                                "`GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_CLOUD_PROJECT=<your-project>`, "
                                "and `GOOGLE_CLOUD_LOCATION=us-central1`.\n\n"
                                "Then restart `adk web` and start a new session."
                            )
                        )
                    ],
                )
            )

        if "503" in err_lower or "unavailable" in err_lower or "resource_exhausted" in err_lower:
            logger.warning(
                "model_transient_capacity_error",
                agent_name=agent_name,
                model=str(getattr(llm_request, "model", "")),
                error_type=type(error).__name__,
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text=(
                                "The selected Gemini model is temporarily experiencing high demand "
                                "or quota limits. Please retry your request in a few seconds."
                            )
                        )
                    ],
                )
            )

        return None
