from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from pydantic import BaseModel

from dataops_agent.config import settings
from dataops_agent.graph.graph import build_graph, invoke_agent
from dataops_agent.graph.state import FailureEvent
from dataops_agent.storage.db import get_db, init_db
from dataops_agent.storage.models import Incident

_boot = time.monotonic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("DataOps Agent API starting…")
    init_db()
    logger.info("database ready")
    yield
    logger.info("shutting down")


def create_app() -> FastAPI:
    app = FastAPI(
        title="DataOps Agent",
        description="Autonomous data pipeline monitoring and remediation",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8501"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app


app = create_app()


# ── Request / response schemas ────────────────────────────────────────────────

class TriggerRequest(BaseModel):
    failure_type: str
    dag_id: str | None = None
    run_id: str | None = None
    dbt_job_id: str | None = None
    alert_message: str | None = None
    triggered_by: str = "manual"


class TriggerResponse(BaseModel):
    incident_id: str
    message: str


class IncidentSummary(BaseModel):
    id: str
    failure_type: str
    status: str
    started_at: str
    root_cause: str | None
    confidence_score: float | None
    safety_tier: str | None


class HealthResponse(BaseModel):
    status: str
    uptime_seconds: float


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.post("/v1/trigger", response_model=TriggerResponse)
async def trigger(body: TriggerRequest, background_tasks: BackgroundTasks) -> TriggerResponse:
    """
    Trigger the agent against a specific failure event.
    The agent runs in a background task — returns immediately with the incident_id.
    """
    event = FailureEvent(
        failure_type=body.failure_type,
        dag_id=body.dag_id,
        run_id=body.run_id,
        dbt_job_id=body.dbt_job_id,
        alert_message=body.alert_message,
        triggered_by=body.triggered_by,
    )
    # run in background so the API stays responsive
    background_tasks.add_task(invoke_agent, event)

    # we don't have the incident_id yet (created inside the agent)
    # return a placeholder — in production, pass it in the event or poll /v1/incidents
    placeholder_id = str(uuid.uuid4())
    logger.info(f"agent triggered  type={body.failure_type}")
    return TriggerResponse(
        incident_id=placeholder_id,
        message=f"Agent triggered for {body.failure_type}. Poll /v1/incidents for status.",
    )


@app.post("/v1/slack/interaction")
async def slack_interaction(request: Request) -> dict:
    """
    Receives Slack interactive component webhook (Approve/Reject buttons).
    Verifies signature, parses the decision, loads the graph checkpoint,
    injects human_decision into state, and resumes the agent.

    This is the HITL resume endpoint — the 40 lines that make pause/resume work.
    """
    body_bytes = await request.body()

    # verify Slack signature if secret is configured
    if settings.slack_signing_secret:
        ts = request.headers.get("X-Slack-Request-Timestamp", "")
        sig = request.headers.get("X-Slack-Signature", "")
        base = f"v0:{ts}:{body_bytes.decode()}"
        expected = "v0=" + hmac.new(
            settings.slack_signing_secret.encode(),
            base.encode(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise HTTPException(401, "Invalid Slack signature")

    # parse the payload
    import urllib.parse, json
    body_str = body_bytes.decode()
    parsed = urllib.parse.parse_qs(body_str)
    payload = json.loads(parsed.get("payload", ["{}"])[0])

    actions = payload.get("actions", [])
    if not actions:
        return {"ok": True}

    action = actions[0]
    value = action.get("value", "")
    if "|" not in value:
        return {"ok": True}

    decision, incident_id = value.split("|", 1)
    decision = decision.strip()  # APPROVED or REJECTED
    logger.info(f"[hitl] decision={decision}  incident={incident_id[:8]}")

    # load checkpoint and resume graph
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver

        with SqliteSaver.from_conn_string("./checkpoints.db") as checkpointer:
            compiled = build_graph(checkpointer=checkpointer)
            thread_config = {"configurable": {"thread_id": incident_id}}

            # inject the human decision and resume from the interrupt point
            compiled.invoke(
                {"human_decision": decision},
                config=thread_config,
            )
        logger.info(f"[hitl] agent resumed  incident={incident_id[:8]}")
    except Exception as e:
        logger.error(f"[hitl] resume failed: {e}")
        raise HTTPException(500, f"Agent resume failed: {e}")

    return {"ok": True}


@app.get("/v1/incidents", response_model=list[IncidentSummary])
def list_incidents(limit: int = 20) -> list[IncidentSummary]:
    """List recent incidents with current status."""
    with get_db() as db:
        rows = (
            db.query(Incident)
            .order_by(Incident.started_at.desc())
            .limit(limit)
            .all()
        )
        return [
            IncidentSummary(
                id=r.id,
                failure_type=r.failure_type,
                status=r.status,
                started_at=r.started_at.isoformat(),
                root_cause=r.root_cause,
                confidence_score=r.confidence_score,
                safety_tier=r.safety_tier,
            )
            for r in rows
        ]


@app.get("/v1/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(
        status="healthy",
        uptime_seconds=round(time.monotonic() - _boot, 1),
    )
