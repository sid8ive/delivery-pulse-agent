"""Integration tests for ADK multi-agent hierarchy, plugins, A2A server, and deploy dry-run."""

from __future__ import annotations

from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from starlette.testclient import TestClient

from delivery_pulse.a2a_server import create_a2a_app
from delivery_pulse.agent import build_adk_app, create_runner
from delivery_pulse.config import Settings
from deployment.agent_engine.deploy import deploy_to_agent_engine


def test_adk_app_wires_multi_agent_topology_plugins_and_compaction() -> None:
    cfg = Settings(enable_context_caching=True, otel_exporter="in_memory")
    adk_app, coordinator = build_adk_app(cfg)

    assert adk_app.name == "delivery_pulse"
    assert adk_app.events_compaction_config is not None
    assert adk_app.context_cache_config is not None
    assert adk_app.resumability_config is not None
    assert adk_app.resumability_config.is_resumable is True

    plugin_names = {p.name for p in adk_app.plugins}
    assert plugin_names == {
        "opentelemetry_tracing_plugin",
        "intent_outcome_audit_plugin",
        "policy_guardrail_plugin",
        "hitl_approval_plugin",
    }

    assert isinstance(coordinator, LlmAgent)
    assert len(coordinator.sub_agents) == 1
    pipeline = coordinator.sub_agents[0]
    assert isinstance(pipeline, SequentialAgent)
    assert len(pipeline.sub_agents) == 4
    assert isinstance(pipeline.sub_agents[0], ParallelAgent)
    assert len(pipeline.sub_agents[0].sub_agents) == 3
    assert isinstance(pipeline.sub_agents[1], LlmAgent)
    assert isinstance(pipeline.sub_agents[2], LoopAgent)
    assert pipeline.sub_agents[2].max_iterations == 3
    assert isinstance(pipeline.sub_agents[3], LlmAgent)

    # Verify strategic model routing across sub-agent tiers
    collector_models = {a.model for a in pipeline.sub_agents[0].sub_agents}
    assert collector_models == {cfg.model_fast}
    assert pipeline.sub_agents[1].model == cfg.model_balanced
    strategist, critic = pipeline.sub_agents[2].sub_agents
    assert strategist.model == cfg.model_reasoning
    assert critic.model == cfg.model_reasoning


def test_runner_and_a2a_server_health_and_agent_card_endpoints() -> None:
    cfg = Settings(otel_exporter="in_memory")
    runner = create_runner(cfg)
    assert runner.app is not None
    assert runner.session_service is not None
    assert runner.memory_service is not None

    a2a_asgi = create_a2a_app(cfg)
    with TestClient(a2a_asgi) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["synthetic_engagements_loaded"] == 5

        card = client.get("/.well-known/agent-card.json")
        assert card.status_code == 200
        card_json = card.json()
        assert card_json["name"] == "DeliveryPulse Governance Agent"
        assert len(card_json["skills"]) == 3


def test_agent_engine_deploy_dry_run_validates_cleanly() -> None:
    res = deploy_to_agent_engine(
        project_id="synthetic-demo-project",
        location="us-central1",
        staging_bucket="gs://synthetic-demo-staging",
        dry_run=True,
    )
    assert res["status"] == "dry_run_validated"
