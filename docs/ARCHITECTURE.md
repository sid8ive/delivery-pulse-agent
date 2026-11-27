# DeliveryPulse Architecture Deep Dive

## 1. Design Principles

1. **Deterministic Governance Math vs. Probabilistic Reasoning:**
   LLMs excel at synthesis, prioritization, and executive communication, but should never guess burn percentages, margins, or compliance status. DeliveryPulse isolates all numerical calculations and rule evaluations (`DG-01`..`DG-08`) inside pure, unit-tested Python (`delivery_pulse/rules/health_engine.py`) and enforces groundedness through both the Agent Constitution and a dedicated `governance_critic_evaluator` loop.

2. **Defense-in-Depth Safety & Governance:**
   Every request passes through four global ADK `BasePlugin` layers registered on `App`:
   - `OpenTelemetryTracingPlugin` — emits nested W3C-linked GenAI semantic spans (`delivery_pulse.run` -> `gen_ai.agent.*` -> `gen_ai.chat.*` -> `gen_ai.tool.*`).
   - `IntentOutcomeAuditPlugin` — records structured JSON `tool_intent` / `agent_intent` logs prior to execution and paired `tool_outcome` / `agent_outcome` logs with `correlation_id`, `matched_intent`, and `latency_ms` afterward.
   - `PolicyGuardrailPlugin` — screens prompts for injection/jailbreak patterns (with optional Google Cloud Model Armor integration), dynamically routes model tiers, compacts oversized prompt histories, blocks high-stakes writes until an audit exists in session state, and scrubs PII from model responses.
   - `HITLApprovalPlugin` — guarantees that no high-stakes tool (`submit_executive_escalation_alert`, `request_change_order_approval`) executes without an explicit ADK `ToolConfirmation(confirmed=True)`.

3. **Non-Blocking Persistent Context & Memory:**
   - **Short-term & Multi-turn Session State:** Stored durably via ADK `DatabaseSessionService` (SQLite locally, Cloud SQL PostgreSQL in Cloud Run, or `VertexAiSessionService` on Agent Engine).
   - **Context Bloat Control:** Combines ADK `EventsCompactionConfig` (`LlmEventSummarizer` on `gemini-flash-lite-latest`), optional ADK `ContextCacheConfig`, and a deterministic `SlidingWindowContextCompactor` token ceiling.
   - **Long-term Semantic Memory:** `PersistentVectorMemoryService` (SQLite + hashed n-gram cosine similarity vectors locally, or `VertexAiMemoryBankService` on Vertex AI) populated asynchronously via `AsyncMemoryConsolidator` (`asyncio.Queue` + background `asyncio.Task`) triggered in `after_agent_callback`. All text is scrubbed by `PIIRedactor` (Google Cloud DLP or deterministic regex fallback) before storage.

4. **Protocol Interoperability (MCP + A2A):**
   - **Inbound (A2A):** `delivery_pulse/a2a_server.py` wraps the ADK coordinator via `to_a2a()` with an explicit protobuf `AgentCard` advertising three enterprise governance skills.
   - **Outbound (MCP):** `mcp_server/psa_mcp_server.py` runs an independent FastMCP server over Streamable HTTP or stdio, consumable by `McpToolset` (`delivery_pulse/tools/mcp_client.py`) with bearer tokens sourced from `SecretProvider` (Google Cloud Secret Manager).

## 2. Multi-Agent Execution Sequence

```mermaid
sequenceDiagram
    actor Operator as Delivery VP / Operator
    participant Coord as delivery_pulse_coordinator (Flash)
    participant Par as parallel_data_collector (3x Flash-Lite)
    participant Aud as health_rules_auditor (Flash)
    participant Loop as remediation_refinement_loop (2x Pro)
    participant HITL as HITLApprovalPlugin + ToolConfirmation
    participant Mem as AsyncMemoryConsolidator

    Operator->>Coord: "Audit ENG-2026-002 and escalate if RED"
    Coord->>Par: Delegate to delivery_health_audit_pipeline
    par Concurrent Telemetry Fetch
        Par->>Par: fetch_engagement_overview
        Par->>Par: list_staffing_allocations & timecards
        Par->>Par: list_milestones & fetch_sow_baseline
    end
    Par->>Aud: Session state snapshots populated
    Aud->>Aud: evaluate_engagement_health_rules + compute_margin_and_burn_forecast
    loop max_iterations=3 until quality_score >= 0.85
        Aud->>Loop: HealthAuditSummary (RED, 5 failures)
        Loop->>Loop: remediation_strategist drafts P0/P1/P2 plan
        Loop->>Loop: governance_critic_evaluator verifies grounding & calls approve_remediation_plan
    end
    Loop->>HITL: executive_action_dispatcher invokes submit_executive_escalation_alert
    HITL-->>Operator: PAUSED — pending_human_confirmation (exact impact payload)
    Coord-->>Mem: after_agent_callback enqueues PII-scrubbed session consolidation (non-blocking)
    Operator->>HITL: Approves ToolConfirmation
    HITL-->>Operator: Dispatched (ESC-002-XXXXXX, human_confirmed=True)
```
