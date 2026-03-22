from __future__ import annotations

import uuid

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.sqlite import SqliteSaver
from loguru import logger

from dataops_agent.config import settings
from dataops_agent.graph.state import AgentState, FailureEvent
from dataops_agent.graph.nodes import (
    observe, diagnose, classify,
    await_human_approval, remediate, report,
)
from dataops_agent.graph.edges import route_by_tier, route_after_hitl
from dataops_agent.storage.db import init_db
from dataops_agent.tools.incident_tools import create_incident


def build_graph(checkpointer=None) -> "CompiledStateGraph":
    """
    Assemble the DataOps Agent state graph.

    Topology:
        START → observe → diagnose → classify
                                        ├── (SAFE_TO_ACT) → remediate → report → END
                                        └── (other) → await_human_approval
                                                            ├── (APPROVED) → remediate → report → END
                                                            └── (REJECTED) → report → END

    interrupt_before=["await_human_approval"] is what makes HITL work:
    the graph pauses at that node, serialises state to the checkpointer,
    and only resumes when invoke() is called again with the same thread_id.
    """
    graph = StateGraph(AgentState)

    graph.add_node("observe",                observe)
    graph.add_node("diagnose",               diagnose)
    graph.add_node("classify",               classify)
    graph.add_node("await_human_approval",   await_human_approval)
    graph.add_node("remediate",              remediate)
    graph.add_node("report",                 report)

    graph.add_edge(START,      "observe")
    graph.add_edge("observe",  "diagnose")
    graph.add_edge("diagnose", "classify")

    graph.add_conditional_edges(
        "classify",
        route_by_tier,
        {"remediate": "remediate", "await_human_approval": "await_human_approval"},
    )

    graph.add_conditional_edges(
        "await_human_approval",
        route_after_hitl,
        {"remediate": "remediate", "report": "report"},
    )

    graph.add_edge("remediate", "report")
    graph.add_edge("report",    END)

    compiled = graph.compile(
        checkpointer=checkpointer,
        interrupt_before=["await_human_approval"],
    )
    return compiled


def invoke_agent(failure_event: FailureEvent) -> dict:
    """
    Entry point — creates an incident record, builds the graph, and runs it.
    Returns the final state dict.
    """
    init_db()

    # create incident record
    inc = create_incident.invoke({
        "failure_type": failure_event.failure_type,
        "failure_event": failure_event.model_dump(),
        "triggered_by": failure_event.triggered_by,
    })
    incident_id = inc["incident_id"]

    # use SQLite checkpointer for dev (swap for PostgresSaver in production)
    with SqliteSaver.from_conn_string("./checkpoints.db") as checkpointer:
        compiled = build_graph(checkpointer=checkpointer)
        thread_config = {"configurable": {"thread_id": incident_id}}

        initial_state: AgentState = {
            "failure_event":         failure_event,
            "pipeline_status":       {},
            "task_logs":             "",
            "upstream_health":       {},
            "recent_commits":        [],
            "downstream_impact":     {},
            "diagnosis":             None,
            "classification":        None,
            "hitl_required":         False,
            "human_decision":        None,
            "actions_attempted":     [],
            "remediation_successful": None,
            "incident_id":           incident_id,
            "langsmith_run_id":      None,
        }

        logger.info(f"agent starting  incident={incident_id[:8]}  type={failure_event.failure_type}")
        result = compiled.invoke(initial_state, config=thread_config)
        logger.info(f"agent finished  incident={incident_id[:8]}")
        return result
