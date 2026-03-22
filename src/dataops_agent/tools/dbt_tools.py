from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel

from dataops_agent.config import settings


class DbtTestFailure(BaseModel):
    test_name: str
    model_name: str
    column_name: str | None
    test_type: str
    failure_message: str
    failing_row_count: int | None = None


class DbtRunResult(BaseModel):
    job_id: str | None
    status: str
    failures: list[DbtTestFailure]
    total_tests: int
    failed_tests: int
    error: str | None = None


class DbtRetryResult(BaseModel):
    job_id: str
    triggered: bool
    error: str | None = None


def _parse_run_results(raw: dict) -> list[DbtTestFailure]:
    out = []
    for result in raw.get("results", []):
        if result.get("status") not in ("fail", "error"):
            continue
        node_id = result.get("unique_id", "")
        parts = node_id.split(".")
        test_name = parts[2] if len(parts) > 2 else node_id

        model_name = test_name
        for prefix in ["not_null_", "unique_", "accepted_values_", "relationships_"]:
            if test_name.startswith(prefix):
                remainder = test_name[len(prefix):]
                for pfx in ("stg_", "int_", "fct_", "dim_", "mart_"):
                    if pfx in remainder:
                        idx = remainder.index(pfx)
                        model_name = remainder[idx:].split("_")[0] + "_" + remainder[idx:].split("_")[1]
                        break
                break

        test_type = "custom"
        for t in ["not_null", "unique", "accepted_values", "relationships"]:
            if test_name.startswith(t):
                test_type = t
                break

        out.append(DbtTestFailure(
            test_name=test_name,
            model_name=model_name,
            column_name=None,
            test_type=test_type,
            failure_message=result.get("message", ""),
            failing_row_count=result.get("failures"),
        ))
    return out


@tool
def get_dbt_test_failures(job_id: str | None = None, use_local: bool = True) -> dict:
    """
    Fetch dbt test failure details from the most recent run.
    Reads run_results.json locally (default) or from dbt Cloud API.

    Args:
        job_id: dbt Cloud job ID (only required when use_local=False).
        use_local: Read from local dbt project target/ directory.
    """
    logger.info(f"[dbt] get_dbt_test_failures  local={use_local}")
    try:
        if use_local or not settings.dbt_cloud_api_key:
            results_path = Path(settings.dbt_project_dir) / "target" / "run_results.json"
            if not results_path.exists():
                raise FileNotFoundError(f"run_results.json not found at {results_path}")
            raw = json.loads(results_path.read_text())
        else:
            with httpx.Client(timeout=30) as c:
                runs = c.get(
                    f"https://cloud.getdbt.com/api/v2/accounts/{settings.dbt_cloud_account_id}/runs/",
                    headers={"Authorization": f"Token {settings.dbt_cloud_api_key}"},
                    params={"job_definition_id": job_id, "order_by": "-id", "limit": 1},
                )
                runs.raise_for_status()
                run_id = runs.json()["data"][0]["id"]
                artifact = c.get(
                    f"https://cloud.getdbt.com/api/v2/accounts/{settings.dbt_cloud_account_id}"
                    f"/runs/{run_id}/artifacts/run_results.json",
                    headers={"Authorization": f"Token {settings.dbt_cloud_api_key}"},
                )
                artifact.raise_for_status()
                raw = artifact.json()

        failures = _parse_run_results(raw)
        total = len(raw.get("results", []))
        return DbtRunResult(
            job_id=job_id, status="error" if failures else "success",
            failures=failures, total_tests=total, failed_tests=len(failures),
        ).model_dump()

    except FileNotFoundError as e:
        logger.warning(f"[dbt] {e}")
        return DbtRunResult(
            job_id=job_id, status="unknown", failures=[], total_tests=0, failed_tests=0,
            error=str(e),
        ).model_dump()
    except Exception as e:
        logger.error(f"[dbt] {e}")
        return DbtRunResult(
            job_id=job_id, status="unknown", failures=[], total_tests=0, failed_tests=0,
            error=str(e),
        ).model_dump()


@tool
def retry_dbt_job(job_id: str) -> dict:
    """
    Re-run a dbt job via dbt Cloud API, or via CLI if running locally.
    Only called for SAFE_TO_ACT failures.

    Args:
        job_id: dbt Cloud job ID.
    """
    logger.info(f"[dbt] retry_dbt_job  job={job_id}")
    try:
        if not settings.dbt_cloud_api_key:
            r = subprocess.run(
                ["dbt", "test", "--project-dir", settings.dbt_project_dir],
                capture_output=True, text=True, timeout=300,
            )
            return DbtRetryResult(
                job_id=job_id, triggered=True,
                error=None if r.returncode == 0 else r.stderr[:500],
            ).model_dump()

        with httpx.Client(timeout=30) as c:
            r = c.post(
                f"https://cloud.getdbt.com/api/v2/accounts/{settings.dbt_cloud_account_id}"
                f"/jobs/{job_id}/run/",
                headers={"Authorization": f"Token {settings.dbt_cloud_api_key}"},
                json={"cause": "DataOps Agent — automated retry"},
            )
            r.raise_for_status()
            return DbtRetryResult(job_id=job_id, triggered=True).model_dump()
    except Exception as e:
        logger.error(f"[dbt] retry failed: {e}")
        return DbtRetryResult(job_id=job_id, triggered=False, error=str(e)).model_dump()
