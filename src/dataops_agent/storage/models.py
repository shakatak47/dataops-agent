from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean, Column, DateTime, Float,
    ForeignKey, Integer, JSON, String, Text,
)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


def _uuid() -> str:
    return str(uuid.uuid4())


class Incident(Base):
    __tablename__ = "incidents"

    id              = Column(String(36), primary_key=True, default=_uuid)
    failure_type    = Column(String(50), nullable=False)
    failure_event   = Column(JSON, nullable=False)
    triggered_by    = Column(String(50), default="manual")  # manual / scheduled / alert
    started_at      = Column(DateTime, default=datetime.utcnow)
    resolved_at     = Column(DateTime, nullable=True)
    status          = Column(String(30), default="running")
    # running | auto_resolved | escalated_pending
    # escalated_approved | escalated_rejected | failed

    root_cause             = Column(Text, nullable=True)
    confidence_score       = Column(Float, nullable=True)
    safety_tier            = Column(String(30), nullable=True)
    human_decision         = Column(String(20), nullable=True)   # APPROVED / REJECTED
    remediation_successful = Column(Boolean, nullable=True)

    langsmith_run_id   = Column(String(100), nullable=True)
    langsmith_trace_url = Column(String(500), nullable=True)

    actions     = relationship("IncidentAction", back_populates="incident", cascade="all, delete-orphan")
    hitl        = relationship("HitlRequest",    back_populates="incident", uselist=False)


class IncidentAction(Base):
    __tablename__ = "incident_actions"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    incident_id = Column(String(36), ForeignKey("incidents.id"), nullable=False)
    action_type = Column(String(50), nullable=False)
    tool_name   = Column(String(100), nullable=False)
    tool_input  = Column(JSON, nullable=True)
    tool_output = Column(JSON, nullable=True)
    succeeded   = Column(Boolean, default=True)
    error_msg   = Column(Text, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    timestamp   = Column(DateTime, default=datetime.utcnow)

    incident = relationship("Incident", back_populates="actions")


class HitlRequest(Base):
    __tablename__ = "hitl_requests"

    id                = Column(Integer, primary_key=True, autoincrement=True)
    incident_id       = Column(String(36), ForeignKey("incidents.id"), unique=True, nullable=False)
    slack_message_ts  = Column(String(50), nullable=True)
    slack_channel     = Column(String(100), nullable=True)
    requested_at      = Column(DateTime, default=datetime.utcnow)
    decided_at        = Column(DateTime, nullable=True)
    decision          = Column(String(20), nullable=True)   # APPROVED / REJECTED
    decided_by        = Column(String(100), nullable=True)

    incident = relationship("Incident", back_populates="hitl")
