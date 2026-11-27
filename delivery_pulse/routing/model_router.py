"""Strategic Model Router across Gemini Flash-Lite, Flash, and Pro tiers.

Implements both static role-based assignment (fast collectors on Flash-Lite,
coordinators/auditors on Flash, remediation strategists and critics on Pro)
and dynamic runtime model escalation inside an ADK ``before_model_callback``
when critical RED-status audits or complex multi-constraint recovery prompts
are detected.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.observability.logging import get_logger

logger = get_logger("delivery_pulse.model_router")


class ModelTier(StrEnum):
    """Supported Gemini model tiers mapped to workload characteristics."""

    FAST = "fast"
    BALANCED = "balanced"
    REASONING = "reasoning"


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    """Auditable record of a strategic model routing decision."""

    selected_model: str
    tier: ModelTier
    reason: str
    escalated: bool = False


_COMPLEX_REASONING_MARKERS: tuple[str, ...] = (
    "remediation plan",
    "change order",
    "margin recovery",
    "executive escalation",
    "root cause",
    "trade-off",
    "tradeoff",
    "re-baseline",
    "rebaseline",
    "steering committee",
    "critical",
    "compare all",
)

_SIMPLE_LOOKUP_MARKERS: tuple[str, ...] = (
    "list engagements",
    "list active",
    "who is the sponsor",
    "who is the delivery manager",
    "what is the status of",
    "show engagements",
)


class ModelRouter:
    """Selects the optimal Gemini model tier for each agent role and runtime turn."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def model_for_tier(self, tier: ModelTier) -> str:
        """Resolve a logical ``ModelTier`` to its configured Gemini model identifier."""
        if tier is ModelTier.FAST:
            return self._settings.model_fast
        if tier is ModelTier.REASONING:
            return self._settings.model_reasoning
        return self._settings.model_balanced

    def route_for_agent_role(self, agent_role: str) -> RoutingDecision:
        """Return static tier assignment based on sub-agent architectural responsibility."""
        role = agent_role.lower()
        if any(token in role for token in ("collector", "compactor", "summarizer", "lookup")):
            return RoutingDecision(
                selected_model=self.model_for_tier(ModelTier.FAST),
                tier=ModelTier.FAST,
                reason=f"Role '{agent_role}' performs high-throughput parallel retrieval/summarization.",
            )
        if any(token in role for token in ("strategist", "critic", "planner", "evaluator")):
            return RoutingDecision(
                selected_model=self.model_for_tier(ModelTier.REASONING),
                tier=ModelTier.REASONING,
                reason=f"Role '{agent_role}' performs complex multi-constraint planning or self-critique.",
            )
        return RoutingDecision(
            selected_model=self.model_for_tier(ModelTier.BALANCED),
            tier=ModelTier.BALANCED,
            reason=f"Role '{agent_role}' performs balanced coordination and deterministic synthesis.",
        )

    def select_runtime_model(
        self,
        *,
        agent_name: str,
        prompt_text: str,
        session_state: dict[str, Any] | None = None,
        current_model: str | None = None,
    ) -> RoutingDecision:
        """Dynamically select or escalate the model tier based on prompt and session signals."""
        state = session_state or {}
        base_decision = self.route_for_agent_role(agent_name)

        if not self._settings.enable_dynamic_model_routing:
            return RoutingDecision(
                selected_model=current_model or base_decision.selected_model,
                tier=base_decision.tier,
                reason="Dynamic model routing disabled; keeping configured agent model.",
                escalated=False,
            )

        lowered = prompt_text.lower()
        latest_rag = str(state.get("latest_computed_rag", "")).upper()

        # Escalate to Pro when auditing/acting on a RED engagement or multi-constraint strategy query.
        if latest_rag == "RED" and base_decision.tier is not ModelTier.FAST:
            decision = RoutingDecision(
                selected_model=self.model_for_tier(ModelTier.REASONING),
                tier=ModelTier.REASONING,
                reason="Escalated to reasoning tier because active engagement computed RAG is RED.",
                escalated=True,
            )
        elif any(marker in lowered for marker in _COMPLEX_REASONING_MARKERS) and (
            base_decision.tier is not ModelTier.FAST
        ):
            decision = RoutingDecision(
                selected_model=self.model_for_tier(ModelTier.REASONING),
                tier=ModelTier.REASONING,
                reason="Escalated to reasoning tier due to strategic planning/escalation intent.",
                escalated=True,
            )
        elif (
            base_decision.tier is ModelTier.BALANCED
            and len(prompt_text) < 160
            and any(marker in lowered for marker in _SIMPLE_LOOKUP_MARKERS)
        ):
            decision = RoutingDecision(
                selected_model=self.model_for_tier(ModelTier.FAST),
                tier=ModelTier.FAST,
                reason="Down-routed short factual catalog lookup to fast Flash-Lite tier.",
                escalated=False,
            )
        else:
            decision = base_decision

        logger.info(
            "model_routing_decision",
            agent_name=agent_name,
            selected_model=decision.selected_model,
            tier=decision.tier.value,
            escalated=decision.escalated,
            reason=decision.reason,
        )
        return decision
