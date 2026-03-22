from __future__ import annotations

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel

from dataops_agent.config import settings


class SlackResult(BaseModel):
    sent: bool
    channel: str
    message_ts: str | None = None
    error: str | None = None


def _client() -> WebClient | None:
    if not settings.slack_bot_token:
        return None
    return WebClient(token=settings.slack_bot_token)


def _severity_emoji(tier: str) -> str:
    return {"HIGH": "🔴", "MEDIUM": "🟡", "LOW": "🟢"}.get(tier, "⚪")


@tool
def post_incident_report(
    incident_id: str,
    failure_type: str,
    root_cause: str,
    confidence: float,
    safety_tier: str,
    impact_tier: str,
    actions_taken: list[str],
    downstream_count: int,
    status: str,
    langsmith_url: str | None = None,
) -> dict:
    """
    Post a structured incident report to the Slack alerts channel.
    Called at the end of every agent run regardless of outcome.

    Args:
        incident_id: UUID of the incident.
        failure_type: Category of failure.
        root_cause: Human-readable diagnosis summary.
        confidence: Agent confidence score 0–1.
        safety_tier: SAFE_TO_ACT | SAFE_TO_ATTEMPT | ESCALATE_ONLY.
        impact_tier: LOW | MEDIUM | HIGH.
        actions_taken: List of actions the agent performed.
        downstream_count: Downstream models affected.
        status: auto_resolved | escalated_pending | failed.
        langsmith_url: Optional LangSmith trace URL.
    """
    logger.info(f"[slack] post_incident_report  id={incident_id[:8]}  status={status}")
    emoji = _severity_emoji(impact_tier)
    status_emoji = {"auto_resolved": "✅", "escalated_pending": "⏳", "failed": "❌"}.get(status, "🔄")
    actions_text = "\n".join(f"• {a}" for a in actions_taken) or "• No actions taken"

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"{emoji} DataOps Incident — {failure_type}"}},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": f"*Status*\n{status_emoji} {status.replace('_', ' ').title()}"},
            {"type": "mrkdwn", "text": f"*Impact*\n{emoji} {impact_tier}"},
            {"type": "mrkdwn", "text": f"*Confidence*\n{confidence*100:.0f}%"},
            {"type": "mrkdwn", "text": f"*Safety Tier*\n{safety_tier}"},
            {"type": "mrkdwn", "text": f"*Downstream*\n{downstream_count} models"},
            {"type": "mrkdwn", "text": f"*ID*\n`{incident_id[:8]}`"},
        ]},
        {"type": "divider"},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Root Cause*\n{root_cause}"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Actions Taken*\n{actions_text}"}},
    ]
    if langsmith_url:
        blocks.append({"type": "section", "text": {"type": "mrkdwn",
                        "text": f"*Full Trace*\n<{langsmith_url}|View in LangSmith →>"}})

    client = _client()
    if not client:
        logger.info(
            f"\n{'='*60}\nINCIDENT REPORT (Slack not configured)\n"
            f"ID: {incident_id[:8]}  Type: {failure_type}  Status: {status}\n"
            f"Root cause: {root_cause}\nActions: {actions_taken}\n{'='*60}"
        )
        return SlackResult(sent=False, channel="console", error="Slack not configured").model_dump()
    try:
        r = client.chat_postMessage(
            channel=settings.slack_alerts_channel, blocks=blocks,
            text=f"DataOps Incident: {failure_type} — {status}",
        )
        return SlackResult(sent=True, channel=settings.slack_alerts_channel, message_ts=r["ts"]).model_dump()
    except SlackApiError as e:
        logger.error(f"[slack] {e.response['error']}")
        return SlackResult(sent=False, channel=settings.slack_alerts_channel,
                           error=e.response["error"]).model_dump()


@tool
def post_approval_request(
    incident_id: str,
    failure_type: str,
    root_cause: str,
    confidence: float,
    recommended_action: str,
    impact_tier: str,
    downstream_count: int,
) -> dict:
    """
    Post a human approval request to the Slack approvals channel.
    Includes Approve/Reject buttons. The incident_id is encoded in the
    button action_id so the webhook handler can resume the correct graph.

    Args:
        incident_id: UUID of the incident (encoded in button action).
        failure_type: Type of failure requiring approval.
        root_cause: Agent's diagnosis.
        confidence: Agent's confidence in the diagnosis.
        recommended_action: What the agent wants to do if approved.
        impact_tier: Business impact level.
        downstream_count: Downstream models affected.
    """
    logger.info(f"[slack] post_approval_request  id={incident_id[:8]}")
    emoji = _severity_emoji(impact_tier)
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"⏳ Approval Required — {failure_type}"}},
        {"type": "section", "text": {"type": "mrkdwn",
            "text": f"{emoji} *Impact:* {impact_tier}  |  *Confidence:* {confidence*100:.0f}%  |  *Downstream:* {downstream_count} models"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Diagnosis*\n{root_cause}"}},
        {"type": "section", "text": {"type": "mrkdwn",
            "text": f"*Proposed Action*\n`{recommended_action}`\n\nShould DataOps Agent proceed?"}},
        {"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": "✅ Approve"},
             "style": "primary", "action_id": f"approve_{incident_id}",
             "value": f"APPROVED|{incident_id}"},
            {"type": "button", "text": {"type": "plain_text", "text": "❌ Reject"},
             "style": "danger", "action_id": f"reject_{incident_id}",
             "value": f"REJECTED|{incident_id}"},
        ]},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"Incident: `{incident_id}`"}]},
    ]

    client = _client()
    if not client:
        logger.info(
            f"\n{'='*60}\nAPPROVAL REQUEST (Slack not configured)\n"
            f"ID: {incident_id[:8]}  Type: {failure_type}\nAction: {recommended_action}\n{'='*60}"
        )
        return SlackResult(sent=False, channel="console", error="Slack not configured").model_dump()
    try:
        r = client.chat_postMessage(
            channel=settings.slack_approvals_channel, blocks=blocks,
            text=f"Approval Required: {failure_type} (incident {incident_id[:8]})",
        )
        return SlackResult(sent=True, channel=settings.slack_approvals_channel, message_ts=r["ts"]).model_dump()
    except SlackApiError as e:
        logger.error(f"[slack] {e.response['error']}")
        return SlackResult(sent=False, channel=settings.slack_approvals_channel,
                           error=e.response["error"]).model_dump()
