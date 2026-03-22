import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from dataops_agent.graph.edges import route_by_tier, route_after_hitl
from dataops_agent.graph.state import ClassificationResult, FailureEvent


def _state_with_tier(tier: str) -> dict:
    return {
        "failure_event": FailureEvent(failure_type="DBT_TEST_FAILURE"),
        "classification": ClassificationResult(
            failure_type="DBT_TEST_FAILURE",
            safety_tier=tier,
            recommended_action="RETRY_DBT_JOB",
            reasoning="test",
        ),
        "human_decision": None,
    }


class TestRouteByTier:
    def test_safe_to_act_goes_to_remediate(self):
        assert route_by_tier(_state_with_tier("SAFE_TO_ACT")) == "remediate"

    def test_safe_to_attempt_goes_to_hitl(self):
        assert route_by_tier(_state_with_tier("SAFE_TO_ATTEMPT")) == "await_human_approval"

    def test_escalate_only_goes_to_hitl(self):
        assert route_by_tier(_state_with_tier("ESCALATE_ONLY")) == "await_human_approval"

    def test_no_classification_goes_to_hitl(self):
        state = {"failure_event": FailureEvent(failure_type="UNKNOWN"), "classification": None}
        assert route_by_tier(state) == "await_human_approval"


class TestRouteAfterHitl:
    def test_approved_goes_to_remediate(self):
        state = {"human_decision": "APPROVED"}
        assert route_after_hitl(state) == "remediate"

    def test_rejected_goes_to_report(self):
        state = {"human_decision": "REJECTED"}
        assert route_after_hitl(state) == "report"

    def test_no_decision_goes_to_report(self):
        state = {"human_decision": None}
        assert route_after_hitl(state) == "report"
