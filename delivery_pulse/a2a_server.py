"""A2A (Agent-to-Agent) Protocol HTTP Server with AgentCard & Cloud Run Health Probes.

Exposes the DeliveryPulse multi-agent hierarchy over the open A2A protocol using
ADK's ``to_a2a()`` helper, serving:
- ``GET /.well-known/agent-card.json`` — machine-readable A2A ``AgentCard``
- ``POST /`` — A2A JSON-RPC task execution endpoint
- ``GET /healthz`` — container liveness probe
- ``GET /readyz`` — readiness probe verifying synthetic PSA store & app wiring
"""

from __future__ import annotations

from urllib.parse import urlparse

from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from google.adk.a2a.utils.agent_to_a2a import to_a2a
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from delivery_pulse.agent import build_adk_app, create_runner
from delivery_pulse.config import Settings, get_settings
from delivery_pulse.data.synthetic_psa_store import get_psa_store
from delivery_pulse.observability.logging import configure_logging, get_logger

logger = get_logger("delivery_pulse.a2a_server")


def build_agent_card(settings: Settings | None = None) -> AgentCard:
    """Build the A2A discovery ``AgentCard`` advertising DeliveryPulse skills."""
    cfg = settings or get_settings()
    base_url = cfg.public_base_url.rstrip("/")

    return AgentCard(
        name="DeliveryPulse Governance Agent",
        description=(
            "Strictly synthetic enterprise Professional Services delivery health & "
            "governance multi-agent system built with Google ADK, OpenTelemetry, "
            "persistent semantic memory, and Human-in-the-Loop approval gates."
        ),
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(
                url=f"{base_url}/",
                protocol_binding="JSONRPC",
                protocol_version="0.3.0",
            )
        ],
        capabilities=AgentCapabilities(
            streaming=True,
            push_notifications=False,
        ),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id="delivery_health_audit",
                name="Deterministic Engagement Health Audit",
                description=(
                    "Runs parallel PSA data collection, 8 deterministic governance rules "
                    "(DG-01..DG-08), burn/margin forecasting, and a Pro strategist/critic loop."
                ),
                tags=["governance", "psa", "audit", "multi-agent"],
                examples=[
                    "Run a full delivery health audit on ENG-2026-002.",
                    "Compare computed vs declared RAG status for Helios Grid.",
                ],
            ),
            AgentSkill(
                id="financial_burn_forecast",
                name="Financial Burn & Margin Forecast",
                description=(
                    "Computes hours burn %, schedule elapsed %, projected gross margin, "
                    "and estimate-at-completion overrun with graceful NOT_APPLICABLE handling."
                ),
                tags=["finance", "burn-rate", "margin", "forecast"],
                examples=[
                    "Compute the margin and burn forecast for ENG-2026-005.",
                ],
            ),
            AgentSkill(
                id="hitl_governance_actions",
                name="Human-in-the-Loop Escalations & Change Orders",
                description=(
                    "Initiates executive steering escalations and SOW change orders behind "
                    "explicit ADK ToolConfirmation human approval gates."
                ),
                tags=["hitl", "escalation", "change-order", "governance"],
                examples=[
                    "Audit ENG-2026-002 and draft a CRITICAL executive escalation for my approval.",
                ],
            ),
        ],
    )


def create_a2a_app(settings: Settings | None = None) -> Starlette:
    """Create the ASGI Starlette application serving A2A + Cloud Run health probes."""
    cfg = settings or get_settings()
    configure_logging(cfg)

    _, coordinator = build_adk_app(cfg)
    runner = create_runner(cfg)
    parsed = urlparse(cfg.public_base_url)
    host = parsed.hostname or cfg.host
    port = parsed.port or cfg.port
    protocol = parsed.scheme or "http"

    a2a_app = to_a2a(
        coordinator,
        host=host,
        port=port,
        protocol=protocol,
        agent_card=build_agent_card(cfg),
        runner=runner,
    )

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": cfg.otel_service_name})

    async def readyz(_request: Request) -> JSONResponse:
        engagement_count = len(get_psa_store().list_engagements())
        return JSONResponse(
            {
                "status": "ready",
                "service": cfg.otel_service_name,
                "synthetic_engagements_loaded": engagement_count,
                "session_backend": cfg.session_backend,
                "memory_backend": cfg.memory_backend,
            }
        )

    a2a_app.router.routes.insert(0, Route("/healthz", healthz, methods=["GET"]))
    a2a_app.router.routes.insert(1, Route("/readyz", readyz, methods=["GET"]))

    logger.info(
        "a2a_server_initialized",
        public_base_url=cfg.public_base_url,
        session_backend=cfg.session_backend,
        memory_backend=cfg.memory_backend,
    )
    return a2a_app


class _LazyA2AApp:
    """Lazy ASGI entrypoint so importing this module has no filesystem side effects."""

    def __init__(self) -> None:
        self._inner: Starlette | None = None

    async def __call__(self, scope: dict[str, object], receive: object, send: object) -> None:
        if self._inner is None:
            self._inner = create_a2a_app()
        await self._inner(scope, receive, send)  # type: ignore[arg-type]


# Default ASGI app for `uvicorn delivery_pulse.a2a_server:app`
app = _LazyA2AApp()
