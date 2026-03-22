import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from dataops_agent.config import Settings, SafetyTier, FailureType


class TestSafetyTierLogic:

    def _s(self, safe=0.85, attempt=0.60):
        return Settings(
            confidence_threshold_safe=safe,
            confidence_threshold_attempt=attempt,
        )

    def test_high_confidence_safe_to_act(self):
        assert self._s().safety_tier(0.90, FailureType.DBT_TEST_FAILURE) == SafetyTier.SAFE_TO_ACT

    def test_medium_confidence_safe_to_attempt(self):
        assert self._s().safety_tier(0.70, FailureType.DBT_TEST_FAILURE) == SafetyTier.SAFE_TO_ATTEMPT

    def test_low_confidence_escalate(self):
        assert self._s().safety_tier(0.40, FailureType.DBT_TEST_FAILURE) == SafetyTier.ESCALATE_ONLY

    def test_schema_drift_always_escalates(self):
        # even with perfect confidence, schema drift must escalate
        assert self._s().safety_tier(1.0, FailureType.SCHEMA_DRIFT) == SafetyTier.ESCALATE_ONLY

    def test_boundary_at_safe_threshold(self):
        assert self._s(safe=0.85).safety_tier(0.85, FailureType.AIRFLOW_DAG_FAILURE) == SafetyTier.SAFE_TO_ACT

    def test_boundary_at_attempt_threshold(self):
        assert self._s(attempt=0.60).safety_tier(0.60, FailureType.AIRFLOW_DAG_FAILURE) == SafetyTier.SAFE_TO_ATTEMPT

    def test_just_below_attempt_escalates(self):
        assert self._s(attempt=0.60).safety_tier(0.59, FailureType.AIRFLOW_DAG_FAILURE) == SafetyTier.ESCALATE_ONLY
