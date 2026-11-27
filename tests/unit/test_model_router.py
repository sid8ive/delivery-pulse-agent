"""Unit tests for strategic Gemini Flash-Lite / Flash / Pro model routing."""

from __future__ import annotations

from delivery_pulse.config import Settings
from delivery_pulse.routing.model_router import ModelRouter, ModelTier


def test_static_role_routing_assigns_expected_tiers() -> None:
    router = ModelRouter(
        Settings(
            model_fast="gemini-flash-lite-latest",
            model_balanced="gemini-flash-latest",
            model_reasoning="gemini-pro-latest",
        )
    )
    assert router.route_for_agent_role("engagement_metadata_collector").tier == ModelTier.FAST
    assert router.route_for_agent_role("delivery_pulse_coordinator").tier == ModelTier.BALANCED
    assert router.route_for_agent_role("remediation_strategist").tier == ModelTier.REASONING
    assert router.route_for_agent_role("governance_critic_evaluator").tier == ModelTier.REASONING


def test_dynamic_routing_escalates_red_engagements_and_complex_planning_to_pro() -> None:
    router = ModelRouter(Settings(enable_dynamic_model_routing=True))

    red_decision = router.select_runtime_model(
        agent_name="delivery_pulse_coordinator",
        prompt_text="What should we do next for Helios?",
        session_state={"latest_computed_rag": "RED"},
    )
    assert red_decision.tier == ModelTier.REASONING
    assert red_decision.escalated is True

    strategy_decision = router.select_runtime_model(
        agent_name="delivery_pulse_coordinator",
        prompt_text="Draft a margin recovery remediation plan and change order trade-off analysis.",
    )
    assert strategy_decision.tier == ModelTier.REASONING
    assert strategy_decision.escalated is True


def test_dynamic_routing_downroutes_simple_catalog_queries_to_fast_tier() -> None:
    router = ModelRouter(Settings(enable_dynamic_model_routing=True))
    simple = router.select_runtime_model(
        agent_name="delivery_pulse_coordinator",
        prompt_text="List active engagements",
    )
    assert simple.tier == ModelTier.FAST
    assert simple.escalated is False
