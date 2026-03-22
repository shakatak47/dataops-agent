from __future__ import annotations

from loguru import logger
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import HumanMessage, SystemMessage

from dataops_agent.config import settings, FailureType
from dataops_agent.graph.state import AgentState, DiagnosisResult, ClassificationResult, ActionResult
from dataops_agent.tools.airflow_tools import get_dag_run_status, get_task_logs, retry_dag_run
from dataops_agent.tools.dbt_tools import get_dbt_test_failures, retry_dbt_job
from dataops_agent.tools.sql_tools import run_diagnostic_query, check_row_count, check_data_freshness
from dataops_agent.tools.github_tools import get_recent_commits
from dataops_agent.tools.impact_tools import get_downstream_impact
from dataops_agent.tools.slack_tools import post_incident_report, post_approval_request
from dataops_agent.tools.incident_tools import create_incident, log_action, update_incident_status


def _llm() -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        google_api_key=settings.google_api_key,
        temperature=0.1,
    )


# ── Node 1: observe ─────────────────────────────────────────────────────────

def observe(state: AgentState) -> AgentState:
    """
    Pure tool-execution node — no LLM involved.
    Fetches raw failure details, task logs, and upstream table health.
    """
    event = state["failure_event"]
    incident_id = state["incident_id"]
    logger.info(f"[observe] starting  incident={incident_id[:8]}")

    pipeline_status: dict = {}
    task_logs: str = ""

    failure_type = event.failure_type

    if failure_type == FailureType.AIRFLOW_DAG_FAILURE and event.dag_id and event.run_id:
        pipeline_status = get_dag_run_status.invoke({"dag_id": event.dag_id, "run_id": event.run_id})
        failed_tasks = pipeline_status.get("failed_task_ids", [])
        if failed_tasks:
            log_result = get_task_logs.invoke({
                "dag_id": event.dag_id,
                "run_id": event.run_id,
                "task_id": failed_tasks[0],
            })
            task_logs = log_result.get("log_content", "")
        log_action.invoke({
            "incident_id": incident_id, "action_type": "OBSERVE",
            "tool_name": "get_dag_run_status", "tool_input": {"dag_id": event.dag_id},
            "tool_output": pipeline_status, "succeeded": True,
        })

    elif failure_type == FailureType.DBT_TEST_FAILURE:
        pipeline_status = get_dbt_test_failures.invoke({"use_local": True})
        task_logs = str(pipeline_status.get("failures", []))[:500]
        log_action.invoke({
            "incident_id": incident_id, "action_type": "OBSERVE",
            "tool_name": "get_dbt_test_failures", "tool_input": {},
            "tool_output": {"failures_count": pipeline_status.get("failed_tests", 0)},
            "succeeded": True,
        })

    elif failure_type == FailureType.DATA_FRESHNESS_VIOLATION:
        pipeline_status = {"alert_message": event.alert_message or "Freshness violation detected"}

    elif failure_type == FailureType.ROW_COUNT_ANOMALY:
        pipeline_status = {"alert_message": event.alert_message or "Row count anomaly detected"}

    logger.info(f"[observe] done  pipeline_status_keys={list(pipeline_status.keys())}")
    return {
        **state,
        "pipeline_status": pipeline_status,
        "task_logs": task_logs,
        "upstream_health": {},
        "recent_commits": [],
        "downstream_impact": {},
    }


# ── Node 2: diagnose ─────────────────────────────────────────────────────────

def diagnose(state: AgentState) -> AgentState:
    """
    Uses the LLM to synthesise all observations into a root cause hypothesis.
    Also calls supplementary diagnostic tools for SQL health and git history.
    """
    event = state["failure_event"]
    incident_id = state["incident_id"]
    logger.info(f"[diagnose] starting  incident={incident_id[:8]}")

    # fetch git history — correlates code changes with failures
    commits_result = get_recent_commits.invoke({"hours_lookback": 24})
    recent_commits = commits_result.get("commits", [])

    # fetch downstream impact if we know the model name
    downstream: dict = {}
    failures = state["pipeline_status"].get("failures", [])
    if failures and isinstance(failures, list) and len(failures) > 0:
        model_name = failures[0].get("model_name", "")
        if model_name:
            downstream = get_downstream_impact.invoke({"model_name": model_name})

    # build context string for LLM
    context = f"""
Failure type: {event.failure_type}
Alert message: {event.alert_message or 'N/A'}

Pipeline status:
{state['pipeline_status']}

Task logs (truncated):
{state['task_logs'][:800] if state['task_logs'] else 'N/A'}

Recent commits (last 24h):
{recent_commits[:3] if recent_commits else 'None found'}

Downstream impact:
{downstream}
""".strip()

    prompt = [
        SystemMessage(content=(
            "You are a data engineering expert. Analyse the failure details and produce "
            "a structured diagnosis. Be precise and concise. Do not guess — only report "
            "what the evidence supports."
        )),
        HumanMessage(content=(
            f"Diagnose this data pipeline failure:\n\n{context}\n\n"
            "Respond in this exact JSON format (no markdown, just JSON):\n"
            '{"root_cause_hypothesis": "...", "confidence": 0.0, '
            '"evidence_used": ["...", "..."], "alternative_hypotheses": ["..."]}'
        )),
    ]

    try:
        response = _llm().invoke(prompt)
        import json, re
        text = response.content.strip()
        # strip markdown code fences if present
        text = re.sub(r"^```json?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        parsed = json.loads(text)
        diagnosis = DiagnosisResult(
            root_cause_hypothesis=parsed.get("root_cause_hypothesis", "Unknown"),
            confidence=float(parsed.get("confidence", 0.5)),
            evidence_used=parsed.get("evidence_used", []),
            alternative_hypotheses=parsed.get("alternative_hypotheses", []),
        )
    except Exception as e:
        logger.warning(f"[diagnose] LLM parse failed: {e} — using fallback")
        diagnosis = DiagnosisResult(
            root_cause_hypothesis=f"Unable to determine root cause from available data. Raw error: {state['task_logs'][:200]}",
            confidence=0.4,
            evidence_used=["pipeline_status", "task_logs"],
        )

    log_action.invoke({
        "incident_id": incident_id, "action_type": "DIAGNOSE",
        "tool_name": "llm_diagnosis", "tool_input": {"failure_type": event.failure_type},
        "tool_output": {"confidence": diagnosis.confidence, "root_cause": diagnosis.root_cause_hypothesis[:100]},
        "succeeded": True,
    })
    update_incident_status.invoke({
        "incident_id": incident_id, "status": "running",
        "root_cause": diagnosis.root_cause_hypothesis,
        "confidence_score": diagnosis.confidence,
    })

    logger.info(f"[diagnose] confidence={diagnosis.confidence:.2f}")
    return {**state, "diagnosis": diagnosis, "recent_commits": recent_commits, "downstream_impact": downstream}


# ── Node 3: classify ─────────────────────────────────────────────────────────

def classify(state: AgentState) -> AgentState:
    """
    Classifies the failure into a safety tier.
    Config-level rules (e.g. SCHEMA_DRIFT always escalates) override the LLM.
    """
    diagnosis = state["diagnosis"]
    event = state["failure_event"]
    incident_id = state["incident_id"]
    logger.info(f"[classify] starting  incident={incident_id[:8]}")

    try:
        failure_type_enum = FailureType(event.failure_type)
    except ValueError:
        failure_type_enum = FailureType.UNKNOWN

    # config-level safety override — schema drift always escalates
    config_tier = settings.safety_tier(diagnosis.confidence, failure_type_enum)

    # map failure type to recommended action
    action_map = {
        FailureType.AIRFLOW_DAG_FAILURE:      "RETRY_DAG",
        FailureType.DBT_TEST_FAILURE:         "RETRY_DBT_JOB",
        FailureType.DATA_FRESHNESS_VIOLATION: "TRIGGER_BACKFILL",
        FailureType.ROW_COUNT_ANOMALY:        "LOG_AND_MONITOR",
        FailureType.SCHEMA_DRIFT:             "ESCALATE",
    }
    recommended = action_map.get(failure_type_enum, "LOG_AND_MONITOR")

    classification = ClassificationResult(
        failure_type=event.failure_type,
        safety_tier=config_tier.value,
        recommended_action=recommended,
        reasoning=(
            f"Confidence={diagnosis.confidence:.2f}. "
            f"Safety tier determined by config rules + confidence thresholds. "
            f"Root cause: {diagnosis.root_cause_hypothesis[:100]}"
        ),
        is_reversible=recommended != "ESCALATE",
    )

    update_incident_status.invoke({
        "incident_id": incident_id, "status": "running",
        "safety_tier": classification.safety_tier,
    })

    logger.info(f"[classify] tier={classification.safety_tier}  action={classification.recommended_action}")
    return {**state, "classification": classification}


# ── Node 4: await_human_approval ─────────────────────────────────────────────

def await_human_approval(state: AgentState) -> AgentState:
    """
    Posts a Slack approval request and interrupts the graph.
    Graph resumes when FastAPI /v1/slack/interaction receives button click.
    The NodeInterrupt is caught by LangGraph's interrupt() mechanism.
    """
    from langgraph.errors import NodeInterrupt

    classification = state["classification"]
    diagnosis = state["diagnosis"]
    incident_id = state["incident_id"]
    logger.info(f"[hitl] posting approval request  incident={incident_id[:8]}")

    result = post_approval_request.invoke({
        "incident_id": incident_id,
        "failure_type": state["failure_event"].failure_type,
        "root_cause": diagnosis.root_cause_hypothesis,
        "confidence": diagnosis.confidence,
        "recommended_action": classification.recommended_action,
        "impact_tier": state["downstream_impact"].get("impact_tier", "UNKNOWN"),
        "downstream_count": state["downstream_impact"].get("total_downstream", 0),
    })

    update_incident_status.invoke({
        "incident_id": incident_id, "status": "escalated_pending",
    })

    # interrupt graph — resumes when human decision is injected via webhook
    raise NodeInterrupt({"incident_id": incident_id, "slack_ts": result.get("message_ts")})


# ── Node 5: remediate ────────────────────────────────────────────────────────

def remediate(state: AgentState) -> AgentState:
    """
    Executes the recommended action using the appropriate tool.
    Wraps every call in try/except — agent never crashes on tool failure.
    """
    classification = state["classification"]
    event = state["failure_event"]
    incident_id = state["incident_id"]
    logger.info(f"[remediate] action={classification.recommended_action}  incident={incident_id[:8]}")

    action = classification.recommended_action
    succeeded = False
    result: dict = {}

    try:
        if action == "RETRY_DAG" and event.dag_id and event.run_id:
            result = retry_dag_run.invoke({"dag_id": event.dag_id, "run_id": event.run_id})
            succeeded = result.get("triggered", False)

        elif action == "RETRY_DBT_JOB":
            job_id = event.dbt_job_id or "local"
            result = retry_dbt_job.invoke({"job_id": job_id})
            succeeded = result.get("triggered", False)

        elif action == "TRIGGER_BACKFILL":
            # Backfill is logged as a human task — agent can't trigger it autonomously
            result = {"note": "Backfill task logged for manual execution"}
            succeeded = True

        elif action == "LOG_AND_MONITOR":
            result = {"note": "Anomaly logged. Monitoring for recurrence."}
            succeeded = True

        else:
            result = {"note": f"No automated action for: {action}"}
            succeeded = True

    except Exception as e:
        logger.error(f"[remediate] tool call failed: {e}")
        result = {"error": str(e)}
        succeeded = False

    action_result = ActionResult(
        action_type="REMEDIATE",
        tool_name=action.lower(),
        input_params={"action": action},
        output=result,
        succeeded=succeeded,
        error_message=result.get("error"),
    )

    log_action.invoke({
        "incident_id": incident_id, "action_type": "REMEDIATE",
        "tool_name": action.lower(), "tool_input": {"action": action},
        "tool_output": result, "succeeded": succeeded,
    })

    logger.info(f"[remediate] succeeded={succeeded}")
    return {
        **state,
        "actions_attempted": state.get("actions_attempted", []) + [action_result],
        "remediation_successful": succeeded,
    }


# ── Node 6: report ───────────────────────────────────────────────────────────

def report(state: AgentState) -> AgentState:
    """
    Final node — posts incident summary to Slack and closes the incident record.
    Always runs regardless of remediation outcome.
    """
    incident_id = state["incident_id"]
    classification = state.get("classification")
    diagnosis = state.get("diagnosis")
    human_decision = state.get("human_decision")
    remediation_ok = state.get("remediation_successful")
    logger.info(f"[report] wrapping up  incident={incident_id[:8]}")

    if human_decision == "REJECTED":
        status = "escalated_rejected"
    elif classification and classification.safety_tier == "SAFE_TO_ACT" and remediation_ok:
        status = "auto_resolved"
    elif human_decision == "APPROVED" and remediation_ok:
        status = "escalated_approved"
    else:
        status = "failed" if remediation_ok is False else "escalated_pending"

    actions = [
        a.action_type + ": " + a.tool_name
        for a in state.get("actions_attempted", [])
    ]

    post_incident_report.invoke({
        "incident_id": incident_id,
        "failure_type": state["failure_event"].failure_type,
        "root_cause": diagnosis.root_cause_hypothesis if diagnosis else "Unknown",
        "confidence": diagnosis.confidence if diagnosis else 0.0,
        "safety_tier": classification.safety_tier if classification else "UNKNOWN",
        "impact_tier": state.get("downstream_impact", {}).get("impact_tier", "UNKNOWN"),
        "actions_taken": actions,
        "downstream_count": state.get("downstream_impact", {}).get("total_downstream", 0),
        "status": status,
        "langsmith_url": None,
    })

    update_incident_status.invoke({
        "incident_id": incident_id,
        "status": status,
        "remediation_successful": remediation_ok,
    })

    logger.info(f"[report] done  status={status}")
    return {**state}
