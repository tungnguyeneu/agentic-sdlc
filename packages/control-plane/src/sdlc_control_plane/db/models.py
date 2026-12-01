"""Control plane data model (architecture §8). Only the control plane imports this module."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sdlc_contract.clock import utcnow
from sdlc_control_plane.db.base import Base


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow)


class Repository(Base):
    __tablename__ = "repository"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(1000), unique=True)
    stack: Mapped[str] = mapped_column(String(32), default="java")
    build_tool: Mapped[str | None] = mapped_column(String(16))
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    autonomy_level: Mapped[str] = mapped_column(String(16), default="supervised")
    created_at: Mapped[datetime] = _ts()


class WorkItem(Base):
    __tablename__ = "work_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repository_id: Mapped[int] = mapped_column(ForeignKey("repository.id"))
    base_branch: Mapped[str] = mapped_column(String(255))
    branch: Mapped[str | None] = mapped_column(String(255))
    pr_id: Mapped[str | None] = mapped_column(String(64))
    pr_url: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(32), default="open")
    created_at: Mapped[datetime] = _ts()

    repository: Mapped[Repository] = relationship()


class Job(Base):
    __tablename__ = "job"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_item.id"))
    kind: Mapped[str] = mapped_column(String(32))
    request_text: Mapped[str] = mapped_column(Text)
    entry_stage: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    budgets: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    pr_title: Mapped[str | None] = mapped_column(String(200))
    pr_section: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts()

    work_item: Mapped[WorkItem] = relationship()


class Run(Base):
    __tablename__ = "run"
    __table_args__ = (Index("ix_run_status_created_at", "status", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("job.id"))
    status: Mapped[str] = mapped_column(String(32))
    current_stage: Mapped[str | None] = mapped_column(String(32))
    worker_token_hash: Mapped[str | None] = mapped_column(String(128))
    launcher: Mapped[str] = mapped_column(String(16), default="docker", server_default="docker")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    job: Mapped[Job] = relationship()
    stage_results: Mapped[list["StageResult"]] = relationship(back_populates="run", order_by="StageResult.id")


class StageResult(Base):
    __tablename__ = "stage_result"
    __table_args__ = (UniqueConstraint("run_id", "stage", "attempt"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    stage: Mapped[str] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32))
    checkpoint_sha: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))

    run: Mapped[Run] = relationship(back_populates="stage_results")


class GateResult(Base):
    __tablename__ = "gate_result"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stage_result_id: Mapped[int] = mapped_column(ForeignKey("stage_result.id"))
    gate: Mapped[str] = mapped_column(String(64))
    passed: Mapped[bool] = mapped_column(Boolean)
    summary: Mapped[str] = mapped_column(Text)
    report_ref: Mapped[str | None] = mapped_column(String(500))


class Artifact(Base):
    __tablename__ = "artifact"
    __table_args__ = (UniqueConstraint("run_id", "name", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    name: Mapped[str] = mapped_column(String(255))
    version: Mapped[int] = mapped_column(Integer)
    storage_ref: Mapped[str] = mapped_column(String(1000))
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()


class ApprovalRequest(Base):
    """A human wait (architecture §6): approval, question, escalation or manual fix. See sdlc_contract/human.py."""

    __tablename__ = "approval_request"
    __table_args__ = (
        Index("ix_approval_request_status_expires_at", "status", "expires_at"),
        Index("ix_approval_request_run_id", "run_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    stage: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(100))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision: Mapped[str | None] = mapped_column(String(32))
    comment: Mapped[str | None] = mapped_column(Text)
    reentry_stage: Mapped[str | None] = mapped_column(String(32))
    decision_data: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class LogLine(Base):
    """One run log line (architecture §8); streamed to the UI over SSE (`/api/runs/{id}/events`)."""

    __tablename__ = "log_line"
    __table_args__ = (Index("ix_log_line_run_id_id", "run_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    stage: Mapped[str | None] = mapped_column(String(32))
    level: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(Text)
    ts: Mapped[datetime] = _ts()


class Message(Base):
    """A work item mailbox message (architecture §7): pending, delivered to a run, then applied or rejected."""

    __tablename__ = "message"
    __table_args__ = (Index("ix_message_work_item_id_status_id", "work_item_id", "status", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_item_id: Mapped[int] = mapped_column(ForeignKey("work_item.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id"))
    type: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)
    sender: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts()
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = "audit_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    target: Mapped[str] = mapped_column(String(200))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ts: Mapped[datetime] = _ts()
