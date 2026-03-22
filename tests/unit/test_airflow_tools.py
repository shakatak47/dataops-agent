import sys
from pathlib import Path
import pytest
import respx
import httpx

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))


class TestGetDagRunStatus:

    @respx.mock
    def test_returns_failed_state(self):
        from dataops_agent.tools.airflow_tools import get_dag_run_status
        respx.get("http://localhost:8080/api/v1/dags/my_dag/dagRuns/run_1").mock(
            return_value=httpx.Response(200, json={"state": "failed", "start_date": None, "end_date": None})
        )
        respx.get("http://localhost:8080/api/v1/dags/my_dag/dagRuns/run_1/taskInstances").mock(
            return_value=httpx.Response(200, json={"task_instances": [{"task_id": "task_a"}]})
        )
        r = get_dag_run_status.invoke({"dag_id": "my_dag", "run_id": "run_1"})
        assert r["state"] == "failed"
        assert "task_a" in r["failed_task_ids"]

    @respx.mock
    def test_handles_404_gracefully(self):
        from dataops_agent.tools.airflow_tools import get_dag_run_status
        respx.get("http://localhost:8080/api/v1/dags/x/dagRuns/y").mock(
            return_value=httpx.Response(404, json={"title": "Not found"})
        )
        r = get_dag_run_status.invoke({"dag_id": "x", "run_id": "y"})
        assert r["state"] == "unknown"
        assert r["error"] is not None

    @respx.mock
    def test_handles_connection_error(self):
        from dataops_agent.tools.airflow_tools import get_dag_run_status
        respx.get("http://localhost:8080/api/v1/dags/a/dagRuns/b").mock(
            side_effect=httpx.ConnectError("refused")
        )
        r = get_dag_run_status.invoke({"dag_id": "a", "run_id": "b"})
        assert r["error"] is not None
        assert r["failed_task_ids"] == []


class TestRetryDagRun:

    @respx.mock
    def test_successful_retry(self):
        from dataops_agent.tools.airflow_tools import retry_dag_run
        respx.post("http://localhost:8080/api/v1/dags/dag1/clearTaskInstances").mock(
            return_value=httpx.Response(200, json={"task_instances": []})
        )
        r = retry_dag_run.invoke({"dag_id": "dag1", "run_id": "run_1"})
        assert r["triggered"] is True
        assert r["error"] is None

    @respx.mock
    def test_forbidden_returns_not_triggered(self):
        from dataops_agent.tools.airflow_tools import retry_dag_run
        respx.post("http://localhost:8080/api/v1/dags/dag1/clearTaskInstances").mock(
            return_value=httpx.Response(403, json={"title": "Forbidden"})
        )
        r = retry_dag_run.invoke({"dag_id": "dag1", "run_id": "run_1"})
        assert r["triggered"] is False
        assert r["error"] is not None
