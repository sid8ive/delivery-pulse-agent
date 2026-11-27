"""DeliveryPulse Multi-Agent ADK Architecture & App Definition.

Orchestration Topology (non-monolithic multi-agent hierarchy):
    delivery_pulse_coordinator (LlmAgent, Balanced tier: gemini-flash-latest)
      ├── Quick lookup, memory recall/save, & HITL action tools
      └── delivery_health_audit_pipeline (SequentialAgent)
            ├── 1. parallel_data_collector (ParallelAgent — concurrent retrieval)
            │     ├── engagement_metadata_collector (Fast tier: gemini-flash-lite-latest)
            │     ├── staffing_and_timecard_collector (Fast tier: gemini-flash-lite-latest)
            │     └── milestone_and_sow_collector (Fast tier: gemini-flash-lite-latest)
            ├── 2. health_rules_auditor (LlmAgent, Balanced tier — deterministic rules)
            ├── 3. remediation_refinement_loop (LoopAgent, max_iterations=3)
            │     ├── remediation_strategist (LlmAgent, Reasoning tier: gemini-pro-latest)
            │     └── governance_critic_evaluator (LlmAgent, Reasoning tier: gemini-pro-latest)
            └── 4. executive_action_dispatcher (LlmAgent, Balanced tier + HITL tools)

Global ADK App Plugins & Context Config:
    - OpenTelemetryTracingPlugin (distributed GenAI spans)
    - IntentOutcomeAuditPlugin (paired pre/post intent-vs-outcome structured logs)
    - PolicyGuardrailPlugin (injection defense, dynamic model router, sliding-window guard, PII scrub)
    - HITLApprovalPlugin (explicit human confirmation pause for mutating actions)
    - EventsCompactionConfig + optional ContextCacheConfig + ResumabilityConfig
"""

from __future__ import annotations

from typing import Any

from google.adk.agents import LlmAgent, LoopAgent, ParallelAgent, SequentialAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.apps.app import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.tools.load_memory_tool import LoadMemoryTool
from google.adk.tools.preload_memory_tool import PreloadMemoryTool
from google.genai import types

from delivery_pulse.config import Settings, get_settings
from delivery_pulse.memory.async_consolidator import (
    AsyncMemoryConsolidator,
    get_memory_consolidator,
    set_memory_consolidator,
)
from delivery_pulse.memory.compaction import (
    build_context_cache_config,
    build_events_compaction_config,
)
from delivery_pulse.memory.session_factory import create_session_service
from delivery_pulse.memory.vector_memory import create_memory_service
from delivery_pulse.observability.intent_outcome import IntentOutcomeAuditPlugin
from delivery_pulse.observability.logging import configure_logging, get_logger
from delivery_pulse.observability.tracing import OpenTelemetryTracingPlugin, configure_tracing
from delivery_pulse.plugins.hitl_gate import HITLApprovalPlugin
from delivery_pulse.plugins.policy_guardrails import PolicyGuardrailPlugin
from delivery_pulse.prompts.constitution import (
    COORDINATOR_INSTRUCTION,
    DISPATCHER_INSTRUCTION,
    GOVERNANCE_CRITIC_INSTRUCTION,
    HEALTH_AUDITOR_INSTRUCTION,
    METADATA_COLLECTOR_INSTRUCTION,
    MILESTONE_SOW_COLLECTOR_INSTRUCTION,
    REMEDIATION_STRATEGIST_INSTRUCTION,
    STAFFING_TIMECARD_COLLECTOR_INSTRUCTION,
)
from delivery_pulse.routing.model_router import ModelRouter
from delivery_pulse.tools.analytics_tools import (
    compute_margin_and_burn_forecast,
    evaluate_engagement_health_rules,
)
from delivery_pulse.tools.hitl_actions import (
    approve_remediation_plan,
    request_change_order_approval,
    submit_executive_escalation_alert,
)
from delivery_pulse.tools.mcp_client import build_psa_mcp_toolset
from delivery_pulse.tools.memory_tools import (
    recall_delivery_governance_memory,
    save_engagement_governance_note,
)
from delivery_pulse.tools.psa_tools import (
    fetch_engagement_overview,
    fetch_sow_baseline_estimate,
    list_active_engagements,
    list_engagement_milestones,
    list_engagement_staffing_allocations,
    list_engagement_timecard_entries,
)

logger = get_logger("delivery_pulse.agent")


async def _schedule_async_memory_consolidation(
    callback_context: CallbackContext,
) -> types.Content | None:
    """ADK ``after_agent_callback`` scheduling background session memory consolidation."""
    settings = get_settings()
    if not settings.enable_async_memory_consolidation:
        return None
    inv_ctx = getattr(callback_context, "_invocation_context", None)
    session = getattr(inv_ctx, "session", None) if inv_ctx is not None else None
    if session is not None and getattr(session, "events", None):
        get_memory_consolidator().schedule_session_consolidation(session)
    return None


def build_agent_hierarchy(settings: Settings | None = None) -> LlmAgent:
    """Construct the full DeliveryPulse multi-agent hierarchy with strategic model routing."""
    cfg = settings or get_settings()
    router = ModelRouter(cfg)

    fast_model = router.route_for_agent_role("collector").selected_model
    balanced_model = router.route_for_agent_role("coordinator").selected_model
    reasoning_model = router.route_for_agent_role("strategist").selected_model

    # Stage 1: Parallel Data Collection (3 specialized Fast-tier agents)
    metadata_collector = LlmAgent(
        name="engagement_metadata_collector",
        model=fast_model,
        description="Retrieves synthetic engagement commercial overview and sponsor metadata.",
        instruction=METADATA_COLLECTOR_INSTRUCTION,
        tools=[list_active_engagements, fetch_engagement_overview],
        output_key="engagement_metadata_snapshot",
    )

    staffing_timecard_collector = LlmAgent(
        name="staffing_and_timecard_collector",
        model=fast_model,
        description="Retrieves consultant staffing allocations and weekly timecard backlogs.",
        instruction=STAFFING_TIMECARD_COLLECTOR_INSTRUCTION,
        tools=[
            list_active_engagements,
            list_engagement_staffing_allocations,
            list_engagement_timecard_entries,
        ],
        output_key="staffing_timecard_snapshot",
    )

    milestone_sow_collector = LlmAgent(
        name="milestone_and_sow_collector",
        model=fast_model,
        description="Retrieves contractual milestones and approved SOW baseline estimates.",
        instruction=MILESTONE_SOW_COLLECTOR_INSTRUCTION,
        tools=[
            list_active_engagements,
            list_engagement_milestones,
            fetch_sow_baseline_estimate,
        ],
        output_key="milestone_sow_snapshot",
    )

    parallel_data_collector = ParallelAgent(
        name="parallel_data_collector",
        description="Concurrently collects engagement metadata, staffing/timecards, and milestones/SOW.",
        sub_agents=[
            metadata_collector,
            staffing_timecard_collector,
            milestone_sow_collector,
        ],
    )

    # Stage 2: Deterministic Rules Audit & Financial Forecast
    health_rules_auditor = LlmAgent(
        name="health_rules_auditor",
        model=balanced_model,
        description="Runs deterministic 8-rule governance checks (DG-01..DG-08) and burn/margin forecast.",
        instruction=HEALTH_AUDITOR_INSTRUCTION,
        tools=[evaluate_engagement_health_rules, compute_margin_and_burn_forecast],
        output_key="health_audit_summary",
    )

    # Stage 3: Reasoning/Pro Remediation Strategist <-> Self-Evaluation Critic Loop
    remediation_strategist = LlmAgent(
        name="remediation_strategist",
        model=reasoning_model,
        description="Drafts prioritized P0/P1/P2 executive remediation and margin recovery plans.",
        instruction=REMEDIATION_STRATEGIST_INSTRUCTION,
        output_key="remediation_plan_draft",
    )

    governance_critic = LlmAgent(
        name="governance_critic_evaluator",
        model=reasoning_model,
        description="Self-evaluates remediation plans for evidence grounding and policy compliance.",
        instruction=GOVERNANCE_CRITIC_INSTRUCTION,
        tools=[approve_remediation_plan],
        output_key="critic_review_feedback",
    )

    remediation_refinement_loop = LoopAgent(
        name="remediation_refinement_loop",
        description="Iteratively refines the remediation plan until the Governance Critic approves (>= 0.85).",
        sub_agents=[remediation_strategist, governance_critic],
        max_iterations=3,
    )

    # Stage 4: Executive Brief Presentation & HITL-Gated Action Dispatcher
    executive_action_dispatcher = LlmAgent(
        name="executive_action_dispatcher",
        model=balanced_model,
        description="Presents final executive audit brief and triggers HITL-gated escalations/change orders.",
        instruction=DISPATCHER_INSTRUCTION,
        tools=[
            submit_executive_escalation_alert,
            request_change_order_approval,
            save_engagement_governance_note,
        ],
    )

    delivery_health_audit_pipeline = SequentialAgent(
        name="delivery_health_audit_pipeline",
        description=(
            "End-to-end delivery health governance audit pipeline: parallel data collection -> "
            "deterministic rules & forecast -> Pro strategist/critic refinement loop -> executive brief."
        ),
        sub_agents=[
            parallel_data_collector,
            health_rules_auditor,
            remediation_refinement_loop,
            executive_action_dispatcher,
        ],
    )

    coordinator_tools: list[Any] = [
        PreloadMemoryTool(),
        LoadMemoryTool(),
        list_active_engagements,
        fetch_engagement_overview,
        evaluate_engagement_health_rules,
        compute_margin_and_burn_forecast,
        save_engagement_governance_note,
        recall_delivery_governance_memory,
        submit_executive_escalation_alert,
        request_change_order_approval,
    ]
    if cfg.enable_mcp_toolset:
        coordinator_tools.append(build_psa_mcp_toolset(cfg))

    coordinator = LlmAgent(
        name="delivery_pulse_coordinator",
        model=balanced_model,
        description=(
            "Principal Enterprise Delivery Governance Copilot coordinating synthetic PSA lookups, "
            "multi-agent health audits, semantic memory recall, and HITL-approved escalations."
        ),
        instruction=COORDINATOR_INSTRUCTION,
        tools=coordinator_tools,
        sub_agents=[delivery_health_audit_pipeline],
        after_agent_callback=_schedule_async_memory_consolidation,
    )
    return coordinator


def build_adk_app(settings: Settings | None = None) -> tuple[App, LlmAgent]:
    """Assemble the complete ADK ``App`` with plugins, compaction, caching, and resumability."""
    cfg = settings or get_settings()
    configure_logging(cfg)
    configure_tracing(cfg)

    coordinator = build_agent_hierarchy(cfg)
    plugins = [
        OpenTelemetryTracingPlugin(),
        IntentOutcomeAuditPlugin(),
        PolicyGuardrailPlugin(settings=cfg),
        HITLApprovalPlugin(),
    ]
    adk_app = App(
        name=cfg.app_name,
        root_agent=coordinator,
        plugins=plugins,
        events_compaction_config=build_events_compaction_config(cfg),
        context_cache_config=build_context_cache_config(cfg),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return adk_app, coordinator


def create_runner(settings: Settings | None = None) -> Runner:
    """Create a production ADK ``Runner`` backed by persistent sessions and vector memory."""
    cfg = settings or get_settings()
    adk_app, _ = build_adk_app(cfg)
    session_service = create_session_service(cfg)
    memory_service = create_memory_service(cfg)
    set_memory_consolidator(AsyncMemoryConsolidator(memory_service=memory_service))
    return Runner(
        app=adk_app,
        session_service=session_service,
        memory_service=memory_service,
        auto_create_session=True,
    )


# Standard ADK CLI entrypoints discovered by `adk web`, `adk run`, and `adk eval`.
app, root_agent = build_adk_app()
