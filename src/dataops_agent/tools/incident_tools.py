from __future__ import annotations

import uuid
from datetime import datetime

from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel

from dataops_agent.storage.db import get_db
from dataops_agent.storage.models import Incident, IncidentAction, HitlRequest


class IncidentCreated(BaseModel):
    incident_id: str
    status: str
    error: str | None = None


class ActionLogged(BaseModel):
    incident_id: str
    tool_name: str
    succeeded: bool
    error: str | None = None


class IncidentUpdated(BaseModel):
    incident_id: str
    new_status: str
    error: str | None = None


@tool
def create_incident(failure_type: str, failure_event: dict, triggered_by: str = "manual") -> dict:
    """
    Create an incident record at the start of an agent run.
    Returns the incident_id used to link all subsequent actions.

    Args:
        failure_type: Category of failure (e.g. DBT_TEST_FAILURE).
        failure_event: Raw failure event payload dict.
        triggered_by: manual | scheduled | alert.
    """
    incident_id = str(uuid.uuid4())
    logger.info(f"[incident] create  id={incident_id[:8]}  type={failure_type}")
    try:
        with get_db() as db:
            db.add(Incident(
                id=incident_id,
                failure_type=failure_type,
                failure_event=failure_event,
                triggered_by=triggered_by,
                status="running",
            ))
        return IncidentCreated(incident_id=incident_id, status="running").model_dump()
    except Exception as e:
        logger.error(f"[incident] DB write failed: {e}")
        return IncidentCreated(incident_id=incident_id, status="running",
                               error=f"DB write failed: {e}").model_dump()


@tool
def log_action(
    incident_id: str,
    action_type: str,
    tool_name: str,
    tool_input: dict | None = None,
    tool_output: dict | None = None,
    succeeded: bool = True,
    error_message: str | None = None,
    duration_ms: int | None = None,
) -> dict:
    """
    Log one tool call as an audit trail entry.
    Creates a complete ordered record of everything the agent did.

    Args:
        incident_id: The incident this action belongs to.
        action_type: OBSERVE | DIAGNOSE | REMEDIATE.
        tool_name: Name of the tool called.
        tool_input: Input parameters.
        tool_output: Output from the tool (truncated if large).
        succeeded: Whether the call succeeded.
        error_message: Error message if it failed.
        duration_ms: Execution time in milliseconds.
    """
    logger.debug(f"[incident] log_action  id={incident_id[:8]}  tool={tool_name}  ok={succeeded}")
    try:
        safe_output = tool_output
        if safe_output and len(str(safe_output)) > 2000:
            safe_output = {"truncated": True, "preview": str(tool_output)[:2000]}
        with get_db() as db:
            db.add(IncidentAction(
                incident_id=incident_id,
                action_type=action_type,
                tool_name=tool_name,
                tool_input=tool_input or {},
                tool_output=safe_output or {},
                succeeded=succeeded,
                error_msg=error_message,
                duration_ms=duration_ms,
            ))
        return ActionLogged(incident_id=incident_id, tool_name=tool_name, succeeded=succeeded).model_dump()
    except Exception as e:
        logger.error(f"[incident] log_action DB failed: {e}")
        return ActionLogged(incident_id=incident_id, tool_name=tool_name, succeeded=succeeded,
                            error=str(e)).model_dump()


@tool
def update_incident_status(
    incident_id: str,
    status: str,
    root_cause: str | None = None,
    confidence_score: float | None = None,
    safety_tier: str | None = None,
    remediation_successful: bool | None = None,
    langsmith_run_id: str | None = None,
    langsmith_trace_url: str | None = None,
) -> dict:
    """
    Update an incident record with diagnosis and outcome.

    Args:
        incident_id: Incident to update.
        status: New status string.
        root_cause: Diagnosed root cause from the LLM.
        confidence_score: Agent's confidence 0–1.
        safety_tier: Classification result.
        remediation_successful: Whether the fix worked.
        langsmith_run_id: LangSmith run ID.
        langsmith_trace_url: Direct LangSmith trace URL.
    """
    logger.info(f"[incident] update  id={incident_id[:8]}  status={status}")
    try:
        with get_db() as db:
            inc = db.get(Incident, incident_id)
            if not inc:
                raise ValueError(f"Incident {incident_id} not found")
            inc.status = status
            if root_cause is not None:
                inc.root_cause = root_cause
            if confidence_score is not None:
                inc.confidence_score = confidence_score
            if safety_tier is not None:
                inc.safety_tier = safety_tier
            if remediation_successful is not None:
                inc.remediation_successful = remediation_successful
            if langsmith_run_id is not None:
                inc.langsmith_run_id = langsmith_run_id
            if langsmith_trace_url is not None:
                inc.langsmith_trace_url = langsmith_trace_url
            if status in ("auto_resolved", "escalated_rejected", "failed"):
                inc.resolved_at = datetime.utcnow()
        return IncidentUpdated(incident_id=incident_id, new_status=status).model_dump()
    except Exception as e:
        logger.error(f"[incident] update failed: {e}")
        return IncidentUpdated(incident_id=incident_id, new_status=status, error=str(e)).model_dump()
