# DataOps Agent

![CI](https://img.shields.io/github/actions/workflow/status/shakatak47/dataops-agent/ci.yml?label=CI&style=flat-square)
![Python](https://img.shields.io/badge/python-3.12%2B-blue?style=flat-square)
![LangGraph](https://img.shields.io/badge/LangGraph-0.2%2B-purple?style=flat-square)
![Gemini](https://img.shields.io/badge/Gemini-1.5--flash-orange?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-lightgrey?style=flat-square)

Autonomous LangGraph agent that monitors data pipelines, diagnoses failures using 7 integrated tools, classifies by safety tier, remediates where it can, and escalates to humans via Slack when it cannot — with full observability on every decision.

---

## Background

Data pipeline failures are tedious in a specific way. When an Airflow DAG fails or a dbt test breaks at 3am, someone has to wake up, check logs, figure out if it is a flaky upstream dependency, a schema change, or an actual data problem, decide whether to retry or escalate, and document what happened. Most of that work is mechanical and could be handled by a system with the right tools and a clear decision framework.

The challenge is that "automated remediation" without good guardrails is worse than the problem it solves. I built the safety tier system before anything else — the agent only acts autonomously when confidence is high and the failure type is known to be safe to retry. Schema drift always escalates, no exceptions. For everything in between, it acts but posts a notification so a human can verify.

The human-in-the-loop implementation uses LangGraph's `interrupt_before` mechanism, which means the graph genuinely pauses mid-execution and resumes exactly where it stopped when a Slack button is clicked. It is not polling. The full state is checkpointed to SQLite and the graph restores it on resume.

---

## How it works

```
Failure event (Airflow / dbt / freshness alert)
    ↓
[observe]   → fetch pipeline status + task logs
    ↓
[diagnose]  → SQL health checks + git history + downstream impact
             → LLM synthesises root cause hypothesis + confidence score
    ↓
[classify]  → safety tier assignment (config rules + confidence)
    ↓
    ├── SAFE_TO_ACT ──────────────────→ [remediate] → retry / backfill
    │                                        ↓
    └── SAFE_TO_ATTEMPT / ESCALATE → [await_human_approval]
                                          ↓ (Slack buttons)
                               APPROVED → [remediate]
                               REJECTED → [report]
                                          ↓
                                      [report] → Slack summary
                                          ↓
                                         END
```

Every node transition is checkpointed to SQLite (dev) or PostgreSQL (prod). The HITL pause is implemented via LangGraph's `interrupt_before` — the graph serialises state and waits until the Slack webhook arrives.

---

## Quick start (demo — no infrastructure required)

```bash
git clone https://github.com/shakatak47/dataops-agent
cd dataops-agent
pip install -e ".[dev]"
cp .env.example .env   # add GOOGLE_API_KEY

# Run a synthetic dbt failure scenario — all APIs are mocked
make demo-dbt

# Other scenarios
make demo-airflow
python -m dataops_agent.demo --scenario data_freshness
python -m dataops_agent.demo --scenario schema_drift
python -m dataops_agent.demo --scenario row_count_anomaly
```

The demo patches all external API calls with realistic mock data and runs the full agent graph: observe → diagnose → classify → remediate → report. No Airflow, dbt, GitHub, or Slack required. Completes in under 30 seconds.

---

## Full stack

```bash
# 1. Set environment variables
cp .env.example .env   # add GOOGLE_API_KEY, SLACK_BOT_TOKEN, AIRFLOW_BASE_URL

# 2. Start services
docker compose -f docker/docker-compose.yml up --build

# 3. Trigger the agent
curl -X POST http://localhost:8000/v1/trigger \
  -H "Content-Type: application/json" \
  -d '{"failure_type": "DBT_TEST_FAILURE", "alert_message": "not_null test failed"}'

# 4. Check incident status
curl http://localhost:8000/v1/incidents
```

| Service | URL |
|---|---|
| Agent API + docs | http://localhost:8000/docs |
| Incident dashboard | http://localhost:8501 |

---

## Project structure

```
dataops-agent/
├── src/dataops_agent/
│   ├── graph/
│   │   ├── state.py       AgentState TypedDict + Pydantic models
│   │   ├── nodes.py       6 node functions: observe → diagnose → classify → ...
│   │   ├── edges.py       Conditional routing: route_by_tier, route_after_hitl
│   │   └── graph.py       StateGraph assembly + invoke_agent() entry point
│   ├── tools/
│   │   ├── airflow_tools.py   get_dag_run_status, get_task_logs, retry_dag_run
│   │   ├── dbt_tools.py       get_dbt_test_failures, retry_dbt_job
│   │   ├── sql_tools.py       run_diagnostic_query (read-only), check_row_count, check_freshness
│   │   ├── github_tools.py    get_recent_commits, get_file_diff
│   │   ├── impact_tools.py    get_downstream_impact (parses dbt manifest.json)
│   │   ├── slack_tools.py     post_incident_report, post_approval_request (Block Kit)
│   │   └── incident_tools.py  create_incident, log_action, update_incident_status
│   ├── serving/
│   │   └── app.py         FastAPI: /v1/trigger, /v1/slack/interaction (HITL), /v1/incidents
│   ├── dashboard/
│   │   └── app.py         Streamlit incident dashboard
│   ├── storage/
│   │   ├── models.py      SQLAlchemy ORM: Incident, IncidentAction, HitlRequest
│   │   └── db.py          Engine + session factory
│   ├── config.py          Pydantic Settings + safety tier logic
│   └── demo.py            Synthetic scenario runner (no infrastructure)
├── tests/unit/            test_sql_tools · test_airflow_tools · test_config · test_edges
├── docs/                  agent_design.md · tool_reference.md
├── docker/                Dockerfile · Dockerfile.dashboard · docker-compose.yml
└── .github/workflows/     ci.yml (lint + unit tests + demo scenarios)
```

---

## Safety tier system

| Tier | Condition | Agent behaviour |
|---|---|---|
| `SAFE_TO_ACT` | Confidence ≥ 0.85 and not schema drift | Acts immediately, no human needed |
| `SAFE_TO_ATTEMPT` | Confidence 0.60–0.85 | Acts and posts a notification |
| `ESCALATE_ONLY` | Confidence < 0.60, schema drift, or unknown failure | Slack approval required |

Thresholds are environment variables — no code changes needed to tune them. Schema drift always escalates regardless of confidence, hardcoded in `config.py`. A schema change can cascade across dozens of downstream models and BI reports; the risk of autonomous remediation is too high to automate.

---

## Human-in-the-loop implementation

```python
# graph/graph.py — interrupt_before is what makes HITL work
compiled = graph.compile(
    checkpointer=checkpointer,
    interrupt_before=["await_human_approval"],
)

# serving/app.py — resume on Slack button click
compiled.invoke(
    {"human_decision": decision},     # APPROVED or REJECTED
    config={"configurable": {"thread_id": incident_id}},
)
# graph resumes from await_human_approval with human_decision in state
```

Full explanation in [docs/agent_design.md](docs/agent_design.md).

---

## Tool suite

| Tool | Integration | Purpose |
|---|---|---|
| `get_dag_run_status` | Airflow REST API | Run state + failed task IDs |
| `get_task_logs` | Airflow REST API | Error log extraction (truncated) |
| `retry_dag_run` | Airflow REST API | Clear + re-queue failed tasks |
| `get_dbt_test_failures` | dbt Cloud API / CLI | Structured test failure details |
| `retry_dbt_job` | dbt Cloud API / CLI | Re-run dbt job |
| `run_diagnostic_query` | PostgreSQL (read-only) | Upstream data health checks |
| `check_row_count` | PostgreSQL (read-only) | Row count anomaly investigation |
| `check_data_freshness` | PostgreSQL (read-only) | Freshness violation diagnosis |
| `get_recent_commits` | GitHub API | Correlate failures with code changes |
| `get_file_diff` | GitHub API | Inspect specific model changes |
| `get_downstream_impact` | dbt manifest.json | Which marts and BI reports are affected |
| `post_incident_report` | Slack Block Kit | Structured incident summary |
| `post_approval_request` | Slack Block Kit | HITL Approve/Reject buttons |
| `create_incident` | PostgreSQL | Start audit trail |
| `log_action` | PostgreSQL | Record every tool call |
| `update_incident_status` | PostgreSQL | Update status and diagnosis results |

---

## Development

```bash
pip install -e ".[dev]"
make test      # unit tests
make lint      # ruff
make serve     # FastAPI on :8000
make dashboard # Streamlit on :8501
make demo-dbt  # full agent run, mocked
```

---

*Built by [Shakti Saurabh](https://github.com/shakatak47)*
