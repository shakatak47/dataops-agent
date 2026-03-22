from __future__ import annotations

import httpx
from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel

from dataops_agent.config import settings


class DagRunStatus(BaseModel):
    dag_id: str
    run_id: str
    state: str
    start_date: str | None
    end_date: str | None
    failed_task_ids: list[str]
    error: str | None = None


class TaskLog(BaseModel):
    dag_id: str
    run_id: str
    task_id: str
    log_content: str
    error: str | None = None


class RetryResult(BaseModel):
    dag_id: str
    run_id: str
    triggered: bool
    error: str | None = None


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=settings.airflow_base_url,
        auth=(settings.airflow_username, settings.airflow_password),
        timeout=30.0,
    )


def _truncate(text: str, max_lines: int | None = None) -> str:
    limit = max_lines or settings.log_line_limit
    lines = text.strip().splitlines()
    if len(lines) <= limit:
        return text
    head = lines[:20]
    tail = lines[-(limit - 20):]
    skipped = len(lines) - limit
    return "\n".join(head) + f"\n\n[{skipped} lines omitted]\n\n" + "\n".join(tail)


@tool
def get_dag_run_status(dag_id: str, run_id: str) -> dict:
    """
    Fetch the status of an Airflow DAG run.
    Returns the run state, timestamps, and IDs of any failed tasks.

    Args:
        dag_id: The Airflow DAG identifier.
        run_id: The specific DAG run ID.
    """
    logger.info(f"[airflow] get_dag_run_status  dag={dag_id}  run={run_id}")
    try:
        with _client() as c:
            r = c.get(f"/api/v1/dags/{dag_id}/dagRuns/{run_id}")
            r.raise_for_status()
            data = r.json()

            ti = c.get(
                f"/api/v1/dags/{dag_id}/dagRuns/{run_id}/taskInstances",
                params={"state": "failed"},
            )
            ti.raise_for_status()
            failed = [t["task_id"] for t in ti.json().get("task_instances", [])]

            return DagRunStatus(
                dag_id=dag_id, run_id=run_id,
                state=data.get("state", "unknown"),
                start_date=data.get("start_date"),
                end_date=data.get("end_date"),
                failed_task_ids=failed,
            ).model_dump()
    except httpx.HTTPStatusError as e:
        logger.error(f"[airflow] HTTP {e.response.status_code}")
        return DagRunStatus(
            dag_id=dag_id, run_id=run_id, state="unknown",
            start_date=None, end_date=None, failed_task_ids=[],
            error=f"HTTP {e.response.status_code}: {e.response.text[:200]}",
        ).model_dump()
    except Exception as e:
        logger.error(f"[airflow] {e}")
        return DagRunStatus(
            dag_id=dag_id, run_id=run_id, state="unknown",
            start_date=None, end_date=None, failed_task_ids=[],
            error=str(e),
        ).model_dump()


@tool
def get_task_logs(dag_id: str, run_id: str, task_id: str) -> dict:
    """
    Fetch execution logs for a failed Airflow task.
    Logs are truncated to keep the LLM context manageable.

    Args:
        dag_id: The Airflow DAG identifier.
        run_id: The DAG run ID.
        task_id: The failed task ID.
    """
    logger.info(f"[airflow] get_task_logs  dag={dag_id}  task={task_id}")
    try:
        with _client() as c:
            r = c.get(
                f"/api/v1/dags/{dag_id}/dagRuns/{run_id}/taskInstances/{task_id}/logs/1",
                headers={"Accept": "text/plain"},
            )
            r.raise_for_status()
            return TaskLog(
                dag_id=dag_id, run_id=run_id, task_id=task_id,
                log_content=_truncate(r.text),
            ).model_dump()
    except Exception as e:
        logger.error(f"[airflow] log fetch failed: {e}")
        return TaskLog(dag_id=dag_id, run_id=run_id, task_id=task_id,
                       log_content="", error=str(e)).model_dump()


@tool
def retry_dag_run(dag_id: str, run_id: str) -> dict:
    """
    Clear failed task instances in a DAG run so the scheduler retries them.
    Only called for SAFE_TO_ACT failures — transient errors likely to resolve.

    Args:
        dag_id: The Airflow DAG identifier.
        run_id: The run ID to retry.
    """
    logger.info(f"[airflow] retry_dag_run  dag={dag_id}  run={run_id}")
    try:
        with _client() as c:
            r = c.post(
                f"/api/v1/dags/{dag_id}/clearTaskInstances",
                json={
                    "dag_run_id": run_id,
                    "include_downstream": True,
                    "include_future": False,
                    "include_parentdag": False,
                    "include_upstream": False,
                    "only_failed": True,
                    "reset_dag_runs": True,
                },
            )
            r.raise_for_status()
            return RetryResult(dag_id=dag_id, run_id=run_id, triggered=True).model_dump()
    except Exception as e:
        logger.error(f"[airflow] retry failed: {e}")
        return RetryResult(dag_id=dag_id, run_id=run_id, triggered=False, error=str(e)).model_dump()
