"""
Demo mode — runs the agent against a synthetic failure scenario.
All external API calls are patched with realistic mock responses.
No Airflow, dbt, GitHub, or Slack required.

Usage:
    python -m dataops_agent.demo --scenario dbt_null_failure
    python -m dataops_agent.demo --scenario airflow_dag_failure
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from loguru import logger


SCENARIOS = {
    "dbt_null_failure": {
        "failure_type": "DBT_TEST_FAILURE",
        "alert_message": "not_null_stg_orders_customer_id failed with 142 failing rows",
    },
    "airflow_dag_failure": {
        "failure_type": "AIRFLOW_DAG_FAILURE",
        "dag_id": "data_pipeline_dag",
        "run_id": "scheduled__2024-11-15T07:00:00",
        "alert_message": "DAG failed at task: dbt_run_task",
    },
    "data_freshness": {
        "failure_type": "DATA_FRESHNESS_VIOLATION",
        "alert_message": "stg_orders last refreshed 28 hours ago — threshold is 25h",
    },
    "schema_drift": {
        "failure_type": "SCHEMA_DRIFT",
        "alert_message": "Column 'customer_segment' removed from raw_orders source",
    },
    "row_count_anomaly": {
        "failure_type": "ROW_COUNT_ANOMALY",
        "alert_message": "stg_orders row count dropped 84% vs 7-day average",
    },
}


# realistic mock return values for each tool
MOCK_PIPELINE_STATUS = {
    "DBT_TEST_FAILURE": {
        "status": "error",
        "failed_tests": 2,
        "total_tests": 47,
        "failures": [
            {
                "test_name": "not_null_stg_orders_customer_id",
                "model_name": "stg_orders",
                "test_type": "not_null",
                "failure_message": "Got 142 results, configured to fail if != 0",
                "failing_row_count": 142,
            }
        ],
    },
    "AIRFLOW_DAG_FAILURE": {
        "dag_id": "data_pipeline_dag",
        "run_id": "scheduled__2024-11-15T07:00:00",
        "state": "failed",
        "start_date": "2024-11-15T07:00:00Z",
        "end_date": "2024-11-15T07:05:12Z",
        "failed_task_ids": ["dbt_run_task"],
    },
}

MOCK_TASK_LOG = (
    "[2024-11-15 07:04:58] INFO - Running dbt test...\n"
    "[2024-11-15 07:05:10] ERROR - not_null_stg_orders_customer_id ... FAIL\n"
    "[2024-11-15 07:05:10] ERROR - Failure in test not_null_stg_orders_customer_id\n"
    "[2024-11-15 07:05:12] ERROR - Got 142 results, configured to fail if != 0\n"
    "[2024-11-15 07:05:12] INFO - Done. PASS=45 WARN=0 ERROR=2\n"
)

MOCK_COMMITS = [
    {
        "sha": "abc12345",
        "short_sha": "abc12345",
        "message": "fix: update customer_id join logic in stg_orders",
        "author": "dev_engineer",
        "timestamp": "2024-11-15T05:32:00+00:00",
        "files_changed": ["models/staging/stg_orders.sql"],
        "url": "https://github.com/example/repo/commit/abc12345",
    }
]


def _apply_mocks(scenario_key: str):
    """Context manager that patches all external tool calls with mock data."""
    failure_type = SCENARIOS[scenario_key]["failure_type"]
    pipeline_status = MOCK_PIPELINE_STATUS.get(failure_type, {"status": "unknown"})

    patches = [
        patch("dataops_agent.graph.nodes.get_dag_run_status",
              return_value=pipeline_status),
        patch("dataops_agent.graph.nodes.get_task_logs",
              return_value={"log_content": MOCK_TASK_LOG, "error": None}),
        patch("dataops_agent.graph.nodes.get_dbt_test_failures",
              return_value=pipeline_status),
        patch("dataops_agent.graph.nodes.get_recent_commits",
              return_value={"commits": MOCK_COMMITS, "total": 1, "error": None}),
        patch("dataops_agent.graph.nodes.get_downstream_impact",
              return_value={
                  "failed_model": "stg_orders",
                  "downstream_models": [{"name": "fct_orders", "is_mart": True}],
                  "affected_exposures": [{"name": "Finance Dashboard"}],
                  "total_downstream": 3,
                  "mart_count": 1,
                  "exposure_count": 1,
                  "impact_tier": "HIGH",
              }),
        patch("dataops_agent.graph.nodes.post_incident_report",
              return_value={"sent": False, "channel": "console"}),
        patch("dataops_agent.graph.nodes.post_approval_request",
              return_value={"sent": False, "channel": "console"}),
        patch("dataops_agent.graph.nodes.retry_dag_run",
              return_value={"triggered": True, "error": None}),
        patch("dataops_agent.graph.nodes.retry_dbt_job",
              return_value={"triggered": True, "error": None}),
        patch("dataops_agent.graph.nodes.log_action",
              return_value={"succeeded": True}),
        patch("dataops_agent.graph.nodes.create_incident",
              return_value={"incident_id": "demo-0000-0000-0000", "status": "running"}),
        patch("dataops_agent.graph.nodes.update_incident_status",
              return_value={"new_status": "running"}),
        patch("dataops_agent.tools.incident_tools.get_db"),
    ]
    return patches


def run_demo(scenario_key: str) -> None:
    if scenario_key not in SCENARIOS:
        logger.error(f"Unknown scenario: {scenario_key}")
        logger.info(f"Available: {', '.join(SCENARIOS.keys())}")
        return

    scenario = SCENARIOS[scenario_key]
    logger.info(f"\n{'='*60}")
    logger.info(f"DataOps Agent — Demo Mode")
    logger.info(f"Scenario: {scenario_key}")
    logger.info(f"{'='*60}\n")

    from dataops_agent.graph.graph import invoke_agent
    from dataops_agent.graph.state import FailureEvent

    event = FailureEvent(**scenario, triggered_by="demo")

    patches = _apply_mocks(scenario_key)
    for p in patches:
        p.start()

    try:
        result = invoke_agent(event)
        logger.info(f"\n{'='*60}")
        logger.info("Agent run complete")
        classification = result.get("classification")
        diagnosis = result.get("diagnosis")
        if diagnosis:
            logger.info(f"Root cause:  {diagnosis.root_cause_hypothesis}")
            logger.info(f"Confidence:  {diagnosis.confidence:.0%}")
        if classification:
            logger.info(f"Safety tier: {classification.safety_tier}")
            logger.info(f"Action:      {classification.recommended_action}")
        logger.info(f"{'='*60}\n")
    finally:
        for p in patches:
            p.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", default="dbt_null_failure",
                        choices=list(SCENARIOS.keys()))
    args = parser.parse_args()
    run_demo(args.scenario)
