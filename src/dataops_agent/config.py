from __future__ import annotations

from enum import Enum
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SafetyTier(str, Enum):
    SAFE_TO_ACT     = "SAFE_TO_ACT"      # agent acts without human approval
    SAFE_TO_ATTEMPT = "SAFE_TO_ATTEMPT"  # agent acts + notifies human
    ESCALATE_ONLY   = "ESCALATE_ONLY"    # human approval required before acting


class FailureType(str, Enum):
    DBT_TEST_FAILURE        = "DBT_TEST_FAILURE"
    AIRFLOW_DAG_FAILURE     = "AIRFLOW_DAG_FAILURE"
    DATA_FRESHNESS_VIOLATION = "DATA_FRESHNESS_VIOLATION"
    SCHEMA_DRIFT            = "SCHEMA_DRIFT"
    ROW_COUNT_ANOMALY       = "ROW_COUNT_ANOMALY"
    UNKNOWN                 = "UNKNOWN"


class ActionType(str, Enum):
    RETRY_DAG       = "RETRY_DAG"
    RETRY_DBT_JOB   = "RETRY_DBT_JOB"
    TRIGGER_BACKFILL = "TRIGGER_BACKFILL"
    LOG_AND_MONITOR = "LOG_AND_MONITOR"
    ESCALATE        = "ESCALATE"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # llm
    google_api_key: str = Field(default="")
    gemini_model: str = Field(default="gemini-1.5-flash")

    # langsmith
    langchain_tracing_v2: str = Field(default="false")
    langchain_api_key: str = Field(default="")
    langchain_project: str = Field(default="dataops-agent")

    # database
    database_url: str = Field(default="sqlite:///./dataops_agent.db")

    # airflow
    airflow_base_url: str = Field(default="http://localhost:8080")
    airflow_username: str = Field(default="airflow")
    airflow_password: str = Field(default="airflow")

    # dbt
    dbt_cloud_api_key: str = Field(default="")
    dbt_cloud_account_id: str = Field(default="")
    dbt_project_dir: str = Field(default=".")

    # github
    github_token: str = Field(default="")
    github_repo: str = Field(default="")
    dbt_models_path: str = Field(default="models")

    # slack
    slack_bot_token: str = Field(default="")
    slack_signing_secret: str = Field(default="")
    slack_alerts_channel: str = Field(default="#data-alerts")
    slack_approvals_channel: str = Field(default="#data-approvals")

    # safety thresholds — fully configurable without code changes
    confidence_threshold_safe: float = Field(default=0.85)
    confidence_threshold_attempt: float = Field(default=0.60)
    sql_query_row_limit: int = Field(default=50)
    log_line_limit: int = Field(default=100)

    def safety_tier(self, confidence: float, failure_type: FailureType) -> SafetyTier:
        # schema drift always escalates — too risky to automate
        if failure_type == FailureType.SCHEMA_DRIFT:
            return SafetyTier.ESCALATE_ONLY
        if confidence >= self.confidence_threshold_safe:
            return SafetyTier.SAFE_TO_ACT
        if confidence >= self.confidence_threshold_attempt:
            return SafetyTier.SAFE_TO_ATTEMPT
        return SafetyTier.ESCALATE_ONLY


settings = Settings()
