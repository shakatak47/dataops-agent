# Tool Reference

Every tool the agent can call, with its inputs, outputs, and error behaviour.

---

## Airflow tools

### `get_dag_run_status(dag_id, run_id)`
Fetches the status of a specific Airflow DAG run via the REST API.

| Field | Type | Notes |
|---|---|---|
| `dag_id` | str | Airflow DAG identifier |
| `run_id` | str | Specific run ID (e.g. `scheduled__2024-11-15T07:00:00`) |

Returns `DagRunStatus`: state, start/end dates, failed_task_ids list, error.

On HTTP error or connection failure: returns `state="unknown"` with `error` field populated. Never raises.

---

### `get_task_logs(dag_id, run_id, task_id)`
Fetches execution logs for a specific failed task.
Truncates to first 20 + last 80 lines (configurable via `LOG_LINE_LIMIT`).

Returns `TaskLog`: log_content, error.

---

### `retry_dag_run(dag_id, run_id)`
Clears failed task instances via Airflow's `clearTaskInstances` endpoint.
The scheduler picks up the cleared tasks and re-runs them.

Only called for `SAFE_TO_ACT` failures. Returns `RetryResult`: triggered (bool), error.

---

## dbt tools

### `get_dbt_test_failures(job_id, use_local)`
Parses `run_results.json` to extract structured test failure information.

In local mode (default): reads from `{DBT_PROJECT_DIR}/target/run_results.json`.
In cloud mode: fetches artifact from dbt Cloud API.

Returns `DbtRunResult`: failures list, total_tests, failed_tests, status, error.

Each failure includes: test_name, model_name, test_type, failure_message, failing_row_count.

---

### `retry_dbt_job(job_id)`
Re-runs a dbt job. Uses dbt Cloud API if `DBT_CLOUD_API_KEY` is set,
otherwise falls back to local `dbt test` CLI subprocess.

Returns `DbtRetryResult`: triggered (bool), error.

---

## SQL tools

**All SQL tools enforce read-only access.** Any statement that is not `SELECT`
or `WITH` raises a safety violation and returns an error without execution.

### `run_diagnostic_query(sql, description)`
Executes a read-only query. Results capped at `SQL_QUERY_ROW_LIMIT` rows.

Returns `QueryResult`: columns, rows, row_count, query_ms, sql (with LIMIT added), error.

### `check_row_count(table_name, date_column, date_value)`
Counts rows, optionally filtered by date. Detects row count anomalies.

Returns `RowCountResult`: table, row_count, error.

### `check_data_freshness(table_name, timestamp_column, max_hours_stale)`
Finds the most recent record timestamp and computes hours since then.
Returns `FreshnessResult`: most_recent, hours_since, is_stale, error.

---

## GitHub tools

### `get_recent_commits(path_filter, hours_lookback)`
Fetches commits to the configured repo within the lookback window.
Optionally filters by path (e.g. `models/staging`).

Requires `GITHUB_TOKEN` and `GITHUB_REPO` in `.env`.
Falls back gracefully with an error message if not configured.

Returns `CommitsResult`: commits list (sha, message, author, files_changed), total, error.

### `get_file_diff(sha, filename)`
Gets the diff for a specific file in a commit.
Truncates diffs longer than 1000 chars to stay within context window.

Returns `FileDiffResult`: patch, additions, deletions, error.

---

## Impact tools

### `get_downstream_impact(model_name)`
Parses `{DBT_PROJECT_DIR}/target/manifest.json` to find all models and
BI exposures downstream of the failing model.

Returns `ImpactResult`:
- `downstream_models`: list of DownstreamModel (name, node_id, materialized, tags, is_mart)
- `affected_exposures`: list of dicts (name, type)
- `impact_tier`: LOW | MEDIUM | HIGH
- `total_downstream`, `mart_count`, `exposure_count`

Impact tier logic:
- HIGH: any exposure affected, or 2+ mart tables
- MEDIUM: 1 mart table, or 5+ total downstream models
- LOW: staging/intermediate models only

---

## Slack tools

### `post_incident_report(...)`
Posts a structured Block Kit message to the alerts channel at the end of every run.
Includes severity badge, root cause, confidence score, actions taken, LangSmith link.

Falls back to console logging if `SLACK_BOT_TOKEN` is not configured.

### `post_approval_request(...)`
Posts a Block Kit message with Approve/Reject interactive buttons to the approvals channel.
The `incident_id` is encoded in each button's `action_id` and `value` fields
so the `/v1/slack/interaction` webhook handler can resume the correct graph instance.

---

## Incident tools

### `create_incident(failure_type, failure_event, triggered_by)`
Creates an `Incident` row in the database. Returns the `incident_id` UUID.
If the DB write fails, still returns a valid UUID so the agent can continue.

### `log_action(incident_id, action_type, tool_name, ...)`
Appends one `IncidentAction` row per tool call.
Tool outputs are truncated to 2000 chars to avoid bloating the DB.

### `update_incident_status(incident_id, status, ...)`
Updates the incident with diagnosis results, safety tier, and final status.
Automatically sets `resolved_at` timestamp when status is terminal.
