"""ADK EvalSet structural validation and live AgentEvaluator execution harness.

- Offline CI always validates that every ``eval/evalsets/*.evalset.json`` file
  and ``eval/test_config.json`` conforms to expected schema and references only
  registered DeliveryPulse tool names.
- Live LLM trajectory + rubric evaluation runs when ``RUN_LIVE_EVALS=1`` is set
  with valid Vertex AI or Google AI Studio credentials.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from google.adk.evaluation.agent_evaluator import AgentEvaluator

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
EVALSET_FILES = sorted((EVAL_DIR / "evalsets").glob("*.evalset.json"))
REGISTERED_TOOL_NAMES = {
    "list_active_engagements",
    "fetch_engagement_overview",
    "list_engagement_staffing_allocations",
    "list_engagement_timecard_entries",
    "list_engagement_milestones",
    "fetch_sow_baseline_estimate",
    "evaluate_engagement_health_rules",
    "compute_margin_and_burn_forecast",
    "save_engagement_governance_note",
    "recall_delivery_governance_memory",
    "submit_executive_escalation_alert",
    "request_change_order_approval",
    "approve_remediation_plan",
}


def test_eval_config_and_evalsets_are_well_formed() -> None:
    config = json.loads((EVAL_DIR / "test_config.json").read_text(encoding="utf-8"))
    assert "criteria" in config
    assert config["criteria"]["tool_trajectory_avg_score"] >= 0.8

    assert len(EVALSET_FILES) >= 3
    for path in EVALSET_FILES:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data.get("eval_set_id")
        assert data.get("eval_cases")
        for case in data["eval_cases"]:
            assert case.get("eval_id")
            for turn in case["conversation"]:
                tool_uses = turn.get("intermediate_data", {}).get("tool_uses", [])
                for tool_use in tool_uses:
                    assert tool_use["name"] in REGISTERED_TOOL_NAMES


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_EVALS") != "1",
    reason="Set RUN_LIVE_EVALS=1 with Vertex AI / Gemini credentials to run live ADK evals.",
)
@pytest.mark.parametrize("evalset_path", EVALSET_FILES, ids=lambda p: p.stem)
async def test_live_adk_agent_evaluator(evalset_path: Path) -> None:
    await AgentEvaluator.evaluate(
        agent_module="delivery_pulse",
        eval_dataset_file_path_or_dir=str(evalset_path),
        num_runs=1,
    )
