# DataOps Agent — Design Decisions

Every non-obvious choice in this codebase is documented here.
This file doubles as interview preparation — each section maps to a question
you will likely face when presenting this project.

---

## Why LangGraph over LangChain AgentExecutor?

LangChain's `AgentExecutor` is a loop: call LLM → pick tool → call tool → repeat.
It has no persistent state between steps and no native way to pause and resume.

LangGraph is a directed state graph where:
- Each **node** is a Python function that reads from and writes to a shared `AgentState` dict
- Each **edge** defines allowed transitions between nodes
- A **checkpointer** serialises the full state to disk after every node
- `interrupt_before` causes the graph to pause at a named node and save state

The pause/resume capability is what makes real human-in-the-loop possible.
Without it you need polling, callbacks, or a separate workflow engine.
With LangGraph, the graph literally stops mid-execution and restarts
from the exact same point when `invoke()` is called again with the same `thread_id`.

---

## Why three safety tiers instead of two?

Binary autonomous/escalate forces bad choices:

- Set the threshold low → agent escalates 80% of incidents, humans stop paying attention
- Set it high → agent acts on ambiguous failures, makes things worse

Three tiers handle the real-world middle ground:

| Tier | Condition | Agent behaviour |
|---|---|---|
| SAFE_TO_ACT | High confidence + non-schema failure | Acts immediately, no human notification |
| SAFE_TO_ATTEMPT | Medium confidence or medium impact | Acts, but posts a notification so human can verify |
| ESCALATE_ONLY | Low confidence, schema drift, or high impact | Posts Slack approval request, waits |

Schema drift is hardcoded to ESCALATE_ONLY regardless of confidence.
A schema change can cascade across dozens of downstream models —
the risk of autonomous remediation is too high to automate, ever.

---

## Why structured LLM outputs at every reasoning step?

The diagnose and classify nodes call the LLM and parse the response as JSON
into Pydantic models (`DiagnosisResult`, `ClassificationResult`).

Without structured outputs, LLM responses drift: one run says
`"confidence": "high"` (string), another says `"confidence": 0.87` (float).
The conditional routing logic in `edges.py` reads `classification.safety_tier`
— if that field is missing or the wrong type, the graph crashes or routes incorrectly.

Pydantic enforces the contract: the LLM must return exactly the fields the
graph expects, in the right types, or the node falls back to a safe default.
This is not optional in production agents — it is what separates a demo from
a system you can actually trust.

---

## The HITL interrupt/resume implementation

`await_human_approval` is listed in `interrupt_before` when the graph is compiled.
This means LangGraph automatically pauses the graph before entering that node,
saves the full `AgentState` to the SQLite checkpointer, and raises `GraphInterrupt`.

The FastAPI `/v1/slack/interaction` endpoint receives the Slack webhook
when a human clicks Approve or Reject:

```
1. Verify Slack request signature (hmac.compare_digest)
2. Parse action value: "APPROVED|{incident_id}" or "REJECTED|{incident_id}"
3. Load graph checkpoint: SqliteSaver with thread_id=incident_id
4. Call compiled_graph.invoke({"human_decision": decision}, config=thread_config)
   ↑ passes None-like partial state to resume from checkpoint
5. Graph resumes from await_human_approval node with human_decision in state
6. route_after_hitl() reads human_decision → routes to remediate or report
```

Key insight: passing `{"human_decision": decision}` to `invoke()` on a graph
with an existing checkpoint does not restart the graph. LangGraph merges the
new values into the saved state and resumes from the last interrupt point.
This is the canonical LangGraph HITL pattern.

---

## Why every autonomous action must have a rollback

The rule that defines `SAFE_TO_ACT` is not just confidence — it is:
**the action must be reversible**.

`retry_dag_run` clears failed task instances and re-queues them.
If the retry also fails, the DAG run ends in a failed state again — same as before.
Nothing is worse. The rollback is implicit.

`retry_dbt_job` re-runs dbt tests. If they fail again, the failure is logged.
The data is unchanged. Rollback is implicit.

`TRIGGER_BACKFILL` is treated as a human task (logged, not automated) because
a backfill can write duplicate data if run incorrectly. No clear rollback.
So it stays in ESCALATE territory.

This constraint — no automation without a clear rollback path — is the
engineering discipline that makes agents trustworthy. Documenting it here means
future contributors cannot silently add new automated actions without thinking
about reversal.

---

## Why SQLite for checkpointing in development?

`SqliteSaver` is zero-setup — it creates a local `.db` file on first run.
`PostgresSaver` is the production equivalent and requires a running PostgreSQL
instance plus the `langgraph-checkpoint-postgres` package.

The swap is a one-line change in `graph.py`:

```python
# dev
from langgraph.checkpoint.sqlite import SqliteSaver
with SqliteSaver.from_conn_string("./checkpoints.db") as checkpointer:

# prod
from langgraph.checkpoint.postgres import PostgresSaver
with PostgresSaver.from_conn_string(settings.database_url) as checkpointer:
```

Both implement the same `BaseCheckpointSaver` interface.
No other code changes required.

---

## Why the demo runner uses unittest.mock instead of a test server

Running a real Airflow + dbt + PostgreSQL stack for a demo is a 10-minute
setup barrier for anyone who clones the repo. The demo runner patches the tool
functions directly in the graph nodes module using `unittest.mock.patch`.

The agent's graph, nodes, and routing logic all run for real.
Only the final I/O (HTTP calls, DB writes) is replaced with pre-canned responses.
This gives you a fully observable agent run in under 30 seconds with zero infrastructure.

The key insight: the valuable logic is in the observe → diagnose → classify →
route → remediate → report chain. The tools are thin wrappers around HTTP clients.
Mocking the wrappers without mocking the graph is the right test boundary.

---

## Tool design principles

**Read-only SQL enforcement** — `sql_tools.py` blocks any statement that is not
a `SELECT` or `WITH`. This is done at the string level before SQLAlchemy even
sees the query. An agent that can write to the database is an agent that can
corrupt it. Diagnostic queries are always read-only.

**Log truncation** — Airflow task logs can be hundreds of thousands of lines.
Passing the full log to an LLM would exceed the context window and waste tokens.
The first 20 lines + last 80 lines capture startup messages and the actual error.
The skipped count is shown so nothing is silently lost.

**Graceful degradation** — every tool catches all exceptions and returns an
`error` field rather than raising. The agent continues even when a tool fails.
The alternative — letting tool exceptions propagate — would crash the graph
mid-run and leave the incident record in `running` state with no resolution.
The `report` node always runs via the `report → END` edge.
