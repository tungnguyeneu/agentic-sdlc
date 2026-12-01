"""ApprovalService: human requests on the control plane (architecture §6, §11).

The worker creates a request and waits; the human decides through the public API; a sweep parks the run when the
request expires. Decisions are checked against the options the request offered. Services flush and never commit.
"""

from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from sdlc_contract.clock import utcnow
from sdlc_contract.human import (
    ENDING,
    WAIT_STATUS,
    Decision,
    HumanDecision,
    HumanReply,
    HumanRequest,
    InlineComment,
    RequestKind,
    RequestStatus,
    allowed_reentry,
)
from sdlc_contract.plan import PlanDoc
from sdlc_contract.states import TERMINAL, InvalidTransition, RunStatus, Stage
from sdlc_control_plane.core.runs import NotFound, RunService
from sdlc_control_plane.db.models import ApprovalRequest, Artifact, AuditEvent

MAX_ANSWER_CHARS = 10_000
MAX_COMMENT_CHARS = 20_000
_REENTRY_DECISIONS = frozenset({Decision.REQUEST_CHANGES, Decision.RETRY, Decision.RESUME})


class InvalidDecision(ValueError):
    pass


class NotPending(Exception):
    pass


def to_request(row: ApprovalRequest) -> HumanRequest:
    p = row.payload
    return HumanRequest(
        kind=RequestKind(row.kind),
        stage=Stage(row.stage),
        summary=str(p.get("summary", "")),
        options=tuple(Decision(o) for o in p.get("options", [])),
        artifacts=tuple((str(n), int(v)) for n, v in p.get("artifacts", [])),
        checkpoint_sha=p.get("checkpoint_sha"),
        suggested_reentry=Stage(p["suggested_reentry"]) if p.get("suggested_reentry") else None,
        question=p.get("question"),
        choices=tuple(p.get("choices", [])),
    )


def to_decision(row: ApprovalRequest) -> HumanDecision:
    if row.decision is None:
        raise ValueError(f"approval {row.id} has no decision")
    data = row.decision_data or {}
    return HumanDecision(
        decision=Decision(row.decision),
        comment=row.comment or "",
        reentry_stage=Stage(row.reentry_stage) if row.reentry_stage else None,
        inline_comments=tuple(InlineComment(**c) for c in data.get("inline_comments", [])),
        plan=data.get("plan"),
        answer=data.get("answer"),
        actor=row.decided_by or "",
    )


def _payload(request: HumanRequest) -> dict[str, Any]:
    return {
        "summary": request.summary,
        "options": [o.value for o in request.options],
        "artifacts": [[name, version] for name, version in request.artifacts],
        "checkpoint_sha": request.checkpoint_sha,
        "suggested_reentry": request.suggested_reentry.value if request.suggested_reentry else None,
        "question": request.question,
        "choices": list(request.choices),
    }


def _validate(request: HumanRequest, decision: HumanDecision) -> HumanDecision:
    """The decision as stored: checked against what the request offered, with the re-entry stage resolved."""
    d = decision.decision
    if d not in request.options:
        offered = ", ".join(o.value for o in request.options)
        raise InvalidDecision(f"{d.value} is not offered: options are {offered}")
    if len(decision.comment) > MAX_COMMENT_CHARS:
        raise InvalidDecision(f"comment longer than {MAX_COMMENT_CHARS} characters")
    reentry = decision.reentry_stage
    if d in _REENTRY_DECISIONS:
        reentry = reentry or request.suggested_reentry
        allowed = allowed_reentry(request.kind, d, request.stage)
        if reentry is not None and reentry not in allowed:
            raise InvalidDecision(
                f"re-entry stage {reentry.value} is not allowed: choose one of {', '.join(s.value for s in allowed)}"
            )
    elif reentry is not None:
        raise InvalidDecision(f"re-entry stage is not used with {d.value}")
    plan = decision.plan
    if d is Decision.EDIT:
        try:
            plan = PlanDoc.model_validate(plan if plan is not None else {}).model_dump()
        except ValidationError as exc:
            raise InvalidDecision(f"invalid plan: {exc.error_count()} error(s): {exc.errors()[0]['msg']}") from exc
    elif plan is not None:
        raise InvalidDecision(f"a plan is only used with {Decision.EDIT.value}")
    answer = decision.answer
    if d is Decision.ANSWER:
        if answer is None or not answer.strip():
            raise InvalidDecision("an answer is required")
        if len(answer) > MAX_ANSWER_CHARS:
            raise InvalidDecision(f"answer longer than {MAX_ANSWER_CHARS} characters")
    elif answer is not None:
        raise InvalidDecision(f"an answer is only used with {Decision.ANSWER.value}")
    return HumanDecision(d, decision.comment, reentry, decision.inline_comments, plan, answer, decision.actor)


class ApprovalService:
    def __init__(self, session: Session, clock: Callable[[], datetime] = utcnow) -> None:
        self.session = session
        self.clock = clock
        self.runs = RunService(session, clock=clock)

    def create(
        self, run_id: int, request: HumanRequest, *, expires_in: timedelta, actor: str = "worker"
    ) -> ApprovalRequest:
        target = WAIT_STATUS[request.kind]
        run = self.runs.get_run(run_id, lock=True)
        if run.status != RunStatus.RUNNING:
            raise InvalidTransition(RunStatus(run.status), target)
        now = self.clock()
        row = ApprovalRequest(
            run_id=run_id,
            stage=request.stage.value,
            kind=request.kind.value,
            status=RequestStatus.PENDING.value,
            payload=_payload(request),
            requested_at=now,
            expires_at=now + expires_in,
        )
        self.session.add(row)
        self.session.flush()
        self.runs.transition(run_id, target, actor=actor)
        self._audit(actor, "approval.requested", row, {"run_id": run_id, "kind": row.kind, "stage": row.stage})
        return row

    def get(self, request_id: int, *, lock: bool = False) -> ApprovalRequest:
        stmt = select(ApprovalRequest).where(ApprovalRequest.id == request_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        row = self.session.scalar(stmt)
        if row is None:
            raise NotFound(f"approval {request_id}")
        return row

    def decide(self, request_id: int, decision: HumanDecision, *, actor: str) -> ApprovalRequest:
        row = self.get(request_id, lock=True)
        if row.status != RequestStatus.PENDING:
            raise NotPending(f"approval {request_id} is {row.status}")
        request = to_request(row)
        run = self.runs.get_run(row.run_id, lock=True)
        if run.status != WAIT_STATUS[request.kind]:
            raise NotPending(f"run {row.run_id} is {run.status}")
        checked = _validate(request, decision)
        row.status = RequestStatus.DECIDED.value
        row.decided_by = actor
        row.decided_at = self.clock()
        row.decision = checked.decision.value
        row.comment = checked.comment
        row.reentry_stage = checked.reentry_stage.value if checked.reentry_stage else None
        row.decision_data = {
            "inline_comments": [asdict(c) for c in checked.inline_comments],
            "plan": dict(checked.plan) if checked.plan is not None else None,
            "answer": checked.answer,
        }
        self.session.flush()
        if checked.decision in ENDING:
            error = f"{checked.decision.value} by {actor}" + (f": {checked.comment}" if checked.comment else "")
            self.runs.transition(row.run_id, RunStatus.CANCELLED, actor=actor, error=error)
        else:
            self.runs.transition(row.run_id, RunStatus.RUNNING, actor=actor)
        self._audit(
            actor,
            "approval.decided",
            row,
            {
                "run_id": row.run_id,
                "kind": row.kind,
                "decision": row.decision,
                "comment": row.comment,
                "reentry_stage": row.reentry_stage,
                "checkpoint_sha": request.checkpoint_sha,
                "artifacts": [self._artifact_ref(row.run_id, n, v) for n, v in request.artifacts],
            },
        )
        return row

    def reply(self, run_id: int, request_id: int) -> HumanReply:
        row = self.get(request_id)
        if row.run_id != run_id:
            raise NotFound(f"approval {request_id} of run {run_id}")
        status = RequestStatus(row.status)
        if status is RequestStatus.PENDING:
            run_status = RunStatus(self.runs.get_run(run_id).status)
            if run_status in TERMINAL or run_status is RunStatus.PARKED:
                row.status = RequestStatus.CANCELLED.value
                self.session.flush()
                return HumanReply(RequestStatus.CANCELLED)
        if status is RequestStatus.DECIDED:
            return HumanReply(status, to_decision(row))
        return HumanReply(status)

    def expire_due(self, now: datetime) -> list[int]:
        rows = self.session.scalars(
            select(ApprovalRequest)
            .where(ApprovalRequest.status == RequestStatus.PENDING, ApprovalRequest.expires_at <= now)
            .order_by(ApprovalRequest.id)
            .with_for_update()
        ).all()
        expired: list[int] = []
        for row in rows:
            row.status = RequestStatus.EXPIRED.value
            run = self.runs.get_run(row.run_id, lock=True)
            if run.status == WAIT_STATUS[RequestKind(row.kind)]:
                self.runs.transition(row.run_id, RunStatus.PARKED, actor="system", error=f"approval {row.id} expired")
            self._audit("system", "approval.expired", row, {"run_id": row.run_id, "kind": row.kind})
            expired.append(row.id)
        self.session.flush()
        return expired

    def list(self, status: RequestStatus | None, run_id: int | None, limit: int) -> list[ApprovalRequest]:
        stmt = select(ApprovalRequest).order_by(ApprovalRequest.id.desc()).limit(limit)
        if status is not None:
            stmt = stmt.where(ApprovalRequest.status == status.value)
        if run_id is not None:
            stmt = stmt.where(ApprovalRequest.run_id == run_id)
        return list(self.session.scalars(stmt))

    def _artifact_ref(self, run_id: int, name: str, version: int) -> dict[str, Any]:
        sha = self.session.scalar(
            select(Artifact.sha256).where(Artifact.run_id == run_id, Artifact.name == name, Artifact.version == version)
        )
        return {"name": name, "version": version, "sha256": sha}

    def _audit(self, actor: str, action: str, row: ApprovalRequest, payload: dict[str, Any]) -> None:
        self.session.add(
            AuditEvent(actor=actor, action=action, target=f"approval:{row.id}", payload=payload, ts=self.clock())
        )
