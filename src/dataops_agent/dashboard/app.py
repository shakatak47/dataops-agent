"""
DataOps Agent — Incident Dashboard
Run: streamlit run src/dataops_agent/dashboard/app.py
"""
from __future__ import annotations

import requests
import streamlit as st

API = "http://localhost:8000"

st.set_page_config(page_title="DataOps Agent", page_icon="🤖", layout="wide")
st.title("🤖 DataOps Agent — Incident Dashboard")

# ── Sidebar controls ──────────────────────────────────────────────────────────
with st.sidebar:
    st.header("Trigger agent")
    failure_type = st.selectbox("Failure type", [
        "DBT_TEST_FAILURE",
        "AIRFLOW_DAG_FAILURE",
        "DATA_FRESHNESS_VIOLATION",
        "SCHEMA_DRIFT",
        "ROW_COUNT_ANOMALY",
    ])
    dag_id  = st.text_input("DAG ID (Airflow)", placeholder="my_pipeline_dag")
    run_id  = st.text_input("Run ID (Airflow)", placeholder="scheduled__2024-11-15")
    job_id  = st.text_input("Job ID (dbt)", placeholder="job_123")
    message = st.text_input("Alert message", placeholder="Table freshness violated")

    if st.button("▶ Trigger agent", use_container_width=True, type="primary"):
        try:
            r = requests.post(f"{API}/v1/trigger", json={
                "failure_type": failure_type,
                "dag_id": dag_id or None,
                "run_id": run_id or None,
                "dbt_job_id": job_id or None,
                "alert_message": message or None,
                "triggered_by": "dashboard",
            }, timeout=10)
            if r.status_code == 200:
                st.success("Agent triggered successfully")
            else:
                st.error(f"Error {r.status_code}: {r.text}")
        except requests.exceptions.ConnectionError:
            st.error("Cannot reach API — run `make serve` first")

    st.divider()
    if st.button("🔄 Refresh incidents", use_container_width=True):
        st.rerun()

# ── Incident list ─────────────────────────────────────────────────────────────
st.subheader("Recent incidents")

try:
    resp = requests.get(f"{API}/v1/incidents?limit=50", timeout=5)
    incidents = resp.json() if resp.status_code == 200 else []
except Exception:
    incidents = []
    st.warning("API not reachable. Start the API with `make serve`.")

if not incidents:
    st.info("No incidents yet. Trigger the agent from the sidebar.")
else:
    # status → emoji
    def status_badge(s: str) -> str:
        return {
            "running":            "🔄 Running",
            "auto_resolved":      "✅ Auto resolved",
            "escalated_pending":  "⏳ Pending approval",
            "escalated_approved": "✅ Approved & resolved",
            "escalated_rejected": "🚫 Rejected",
            "failed":             "❌ Failed",
        }.get(s, s)

    def tier_badge(t: str | None) -> str:
        return {"SAFE_TO_ACT": "🟢", "SAFE_TO_ATTEMPT": "🟡", "ESCALATE_ONLY": "🔴"}.get(t or "", "⚪")

    # summary metrics
    total   = len(incidents)
    resolved = sum(1 for i in incidents if i["status"] == "auto_resolved")
    pending  = sum(1 for i in incidents if i["status"] == "escalated_pending")
    failed   = sum(1 for i in incidents if i["status"] == "failed")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total incidents", total)
    c2.metric("Auto-resolved", resolved)
    c3.metric("Pending approval", pending)
    c4.metric("Failed", failed)

    st.divider()

    for inc in incidents:
        with st.expander(
            f"{tier_badge(inc.get('safety_tier'))}  "
            f"`{inc['id'][:8]}`  ·  **{inc['failure_type']}**  ·  "
            f"{status_badge(inc['status'])}  ·  {inc['started_at'][:19]}",
            expanded=inc["status"] in ("running", "escalated_pending"),
        ):
            col1, col2 = st.columns(2)
            with col1:
                st.markdown(f"**Status:** {status_badge(inc['status'])}")
                st.markdown(f"**Safety tier:** {inc.get('safety_tier') or 'Not yet classified'}")
                st.markdown(f"**Confidence:** {f\"{inc['confidence_score']*100:.0f}%\" if inc.get('confidence_score') else 'N/A'}")
            with col2:
                st.markdown("**Root cause:**")
                st.caption(inc.get("root_cause") or "Diagnosis in progress…")

            if inc["status"] == "escalated_pending":
                st.warning(
                    "⏳ Waiting for human approval via Slack. "
                    "Check your #data-approvals channel."
                )
