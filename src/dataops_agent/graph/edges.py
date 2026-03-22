from __future__ import annotations

from dataops_agent.graph.state import AgentState


def route_by_tier(state: AgentState) -> str:
    """
    Conditional edge after classify node.
    SAFE_TO_ACT → remediate directly.
    Anything else → await_human_approval first.
    """
    classification = state.get("classification")
    if classification and classification.safety_tier == "SAFE_TO_ACT":
        return "remediate"
    return "await_human_approval"


def route_after_hitl(state: AgentState) -> str:
    """
    Conditional edge after await_human_approval node.
    APPROVED → remediate.
    REJECTED → report (skip remediation entirely).
    """
    decision = state.get("human_decision")
    if decision == "APPROVED":
        return "remediate"
    return "report"
