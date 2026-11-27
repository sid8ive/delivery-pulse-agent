"""Programmatic deployment script for Vertex AI Agent Engine (Reasoning Engine).

Usage:
    GOOGLE_CLOUD_PROJECT=your-project GOOGLE_CLOUD_LOCATION=us-central1 \
    STAGING_BUCKET=gs://your-staging-bucket \
    uv run python deployment/agent_engine/deploy.py
"""

from __future__ import annotations

import argparse
import os

from delivery_pulse.agent import app as adk_app
from delivery_pulse.observability.logging import configure_logging, get_logger

logger = get_logger("delivery_pulse.deploy.agent_engine")


def deploy_to_agent_engine(
    *,
    project_id: str,
    location: str,
    staging_bucket: str,
    display_name: str = "delivery-pulse-agent",
    dry_run: bool = False,
) -> dict[str, str]:
    """Package and deploy the DeliveryPulse ADK App to Vertex AI Agent Engine."""
    if not project_id or not staging_bucket:
        raise ValueError(
            "Both GOOGLE_CLOUD_PROJECT and STAGING_BUCKET must be provided via environment or flags."
        )

    logger.info(
        "agent_engine_deploy_intent",
        project_id=project_id,
        location=location,
        staging_bucket=staging_bucket,
        display_name=display_name,
        dry_run=dry_run,
    )

    if dry_run:
        return {
            "status": "dry_run_validated",
            "display_name": display_name,
            "project_id": project_id,
            "location": location,
        }

    import vertexai  # type: ignore[import-untyped]
    from vertexai import agent_engines  # type: ignore[import-untyped]

    vertexai.init(project=project_id, location=location, staging_bucket=staging_bucket)
    remote_agent = agent_engines.create(
        agent_engine=adk_app,
        display_name=display_name,
        description=(
            "DeliveryPulse synthetic enterprise delivery health & governance multi-agent "
            "system built with Google ADK."
        ),
        requirements=[
            "google-adk[a2a,eval]>=1.15.0",
            "pydantic>=2.10.0",
            "pydantic-settings>=2.7.0",
            "structlog>=25.1.0",
            "opentelemetry-api>=1.30.0",
            "opentelemetry-sdk>=1.30.0",
            "aiosqlite>=0.20.0",
        ],
        extra_packages=["./delivery_pulse"],
    )
    resource_name = str(remote_agent.resource_name)
    logger.info("agent_engine_deploy_outcome", status="deployed", resource_name=resource_name)
    return {"status": "deployed", "resource_name": resource_name}


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Deploy DeliveryPulse to Vertex AI Agent Engine.")
    parser.add_argument("--project", default=os.environ.get("GOOGLE_CLOUD_PROJECT", ""))
    parser.add_argument(
        "--location", default=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
    )
    parser.add_argument("--staging-bucket", default=os.environ.get("STAGING_BUCKET", ""))
    parser.add_argument("--display-name", default="delivery-pulse-agent")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    result = deploy_to_agent_engine(
        project_id=args.project,
        location=args.location,
        staging_bucket=args.staging_bucket,
        display_name=args.display_name,
        dry_run=args.dry_run,
    )
    logger.info("agent_engine_deploy_complete", result=result)


if __name__ == "__main__":
    main()
