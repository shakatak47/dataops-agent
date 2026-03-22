from __future__ import annotations

from typing import Annotated, Literal, TypedDict
from pydantic import BaseModel


class FailureEvent(BaseModel):
    failure_type: str
    dag_id: str | None = None
    run_id: str | None = None
    dbt_job_id: str | None = None
    alert_message: str | None = None
    triggered_by: str = "manual"


class DiagnosisResult(BaseModel):
    root_cause_hypothesis: str
    confidence: float   # 0.0–1.0
    evidence_used: list[str]
    alternative_hypotheses: list[str] = []


class ClassificationResult(BaseModel):
    failure_type: str
    safety_tier: str            # SAFE_TO_ACT | SAFE_TO_ATTEMPT | ESCALATE_ONLY
    recommended_action: str     # RETRY_DAG | RETRY_DBT_JOB | TRIGGER_BACKFILL | LOG_AND_MONITOR | ESCALATE
    reasoning: str
    is_reversible: bool = True


class ActionResult(BaseModel):
    action_type: str
    tool_name: str
    input_params: dict
    output: dict
    succeeded: bool
    error_message: str | None = None


class AgentState(TypedDict):
    # input
    failure_event: FailureEvent

    # populated in observe node
    pipeline_status: dict
    task_logs: str
    upstream_health: dict
    recent_commits: list[dict]
    downstream_impact: dict

    # populated in diagnose node
    diagnosis: DiagnosisResult | None

    # populated in classify node
    classification: ClassificationResult | None

    # populated in await_human_approval node
    hitl_required: bool
    human_decision: Literal["APPROVED", "REJECTED"] | None

    # populated in remediate node
    actions_attempted: list[ActionResult]
    remediation_successful: bool | None

    # audit
    incident_id: str
    langsmith_run_id: str | None
