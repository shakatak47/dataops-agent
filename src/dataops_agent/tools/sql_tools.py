from __future__ import annotations

import time
from datetime import datetime, timedelta

from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import text

from dataops_agent.config import settings
from dataops_agent.storage.db import engine

_FORBIDDEN = {"UPDATE", "INSERT", "DELETE", "DROP", "CREATE", "ALTER", "TRUNCATE", "GRANT"}


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[dict]
    row_count: int
    query_ms: int | None = None
    sql: str
    error: str | None = None


class RowCountResult(BaseModel):
    table: str
    row_count: int | None
    date_column: str | None = None
    date_filter: str | None = None
    error: str | None = None


class FreshnessResult(BaseModel):
    table: str
    timestamp_column: str
    most_recent: str | None
    hours_since: float | None
    is_stale: bool
    error: str | None = None


def _guard(sql: str) -> None:
    upper = sql.upper()
    for kw in _FORBIDDEN:
        if kw in upper:
            raise ValueError(f"SQL safety violation: {kw} not allowed in diagnostic queries")
    stripped = sql.strip().upper()
    if not (stripped.startswith("SELECT") or stripped.startswith("WITH")):
        raise ValueError(f"Only SELECT / WITH statements allowed. Got: {sql[:50]}")


def _add_limit(sql: str) -> str:
    s = sql.strip().rstrip(";")
    if "LIMIT" not in s.upper():
        return f"{s} LIMIT {settings.sql_query_row_limit}"
    return s


@tool
def run_diagnostic_query(sql: str, description: str = "") -> dict:
    """
    Execute a read-only SQL diagnostic query. Only SELECT and WITH are allowed.
    Results capped at the configured row limit.

    Args:
        sql: A SELECT or WITH SQL statement.
        description: Human-readable description of what this query checks.
    """
    logger.info(f"[sql] {description or sql[:80]}")
    try:
        _guard(sql)
        safe = _add_limit(sql)
        t0 = time.monotonic()
        with engine.connect() as conn:
            result = conn.execute(text(safe))
            cols = list(result.keys())
            rows = [dict(zip(cols, row)) for row in result.fetchall()]
        ms = int((time.monotonic() - t0) * 1000)
        logger.info(f"[sql] {len(rows)} rows  {ms}ms")
        return QueryResult(columns=cols, rows=rows, row_count=len(rows), query_ms=ms, sql=safe).model_dump()
    except ValueError as e:
        logger.error(f"[sql] safety violation: {e}")
        return QueryResult(columns=[], rows=[], row_count=0, sql=sql, error=f"SAFETY: {e}").model_dump()
    except Exception as e:
        logger.error(f"[sql] query failed: {e}")
        return QueryResult(columns=[], rows=[], row_count=0, sql=sql, error=str(e)).model_dump()


@tool
def check_row_count(table_name: str, date_column: str | None = None, date_value: str | None = None) -> dict:
    """
    Count rows in a table, optionally filtered to a specific date.
    Useful for detecting row count anomalies.

    Args:
        table_name: The table to count (schema.table or just table).
        date_column: Optional column to filter by date.
        date_value: Optional date string (e.g. '2024-11-15').
    """
    logger.info(f"[sql] check_row_count  table={table_name}  date={date_value}")
    try:
        if date_column and date_value:
            sql = f"SELECT COUNT(*) AS row_count FROM {table_name} WHERE {date_column}::date = '{date_value}'"
        else:
            sql = f"SELECT COUNT(*) AS row_count FROM {table_name}"
        _guard(sql)
        with engine.connect() as conn:
            row = conn.execute(text(sql)).fetchone()
        count = row[0] if row else 0
        return RowCountResult(table=table_name, row_count=count, date_column=date_column, date_filter=date_value).model_dump()
    except Exception as e:
        logger.error(f"[sql] row count failed: {e}")
        return RowCountResult(table=table_name, row_count=None, error=str(e)).model_dump()


@tool
def check_data_freshness(table_name: str, timestamp_column: str, max_hours_stale: float = 25.0) -> dict:
    """
    Check when the most recent record was written to a table.
    Detects freshness violations — e.g. table hasn't refreshed in 6+ hours.

    Args:
        table_name: The table to check.
        timestamp_column: Column containing record timestamps.
        max_hours_stale: Hours after which data is considered stale.
    """
    logger.info(f"[sql] check_data_freshness  table={table_name}")
    try:
        sql = f"SELECT MAX({timestamp_column}) AS most_recent FROM {table_name}"
        _guard(sql)
        with engine.connect() as conn:
            row = conn.execute(text(sql)).fetchone()
        most_recent = row[0] if row and row[0] else None
        if most_recent is None:
            return FreshnessResult(
                table=table_name, timestamp_column=timestamp_column,
                most_recent=None, hours_since=None, is_stale=True,
                error="Table is empty",
            ).model_dump()
        if isinstance(most_recent, str):
            most_recent = datetime.fromisoformat(most_recent)
        hours = (datetime.utcnow() - most_recent).total_seconds() / 3600
        return FreshnessResult(
            table=table_name, timestamp_column=timestamp_column,
            most_recent=most_recent.isoformat(),
            hours_since=round(hours, 2),
            is_stale=hours > max_hours_stale,
        ).model_dump()
    except Exception as e:
        logger.error(f"[sql] freshness check failed: {e}")
        return FreshnessResult(
            table=table_name, timestamp_column=timestamp_column,
            most_recent=None, hours_since=None, is_stale=True, error=str(e),
        ).model_dump()
