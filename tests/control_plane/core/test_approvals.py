"""ApprovalService: human requests, decisions, audit and expiry (architecture §6, §11)."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.human import (
    Decision,
    HumanDecision,
    HumanRequest,
    InlineComment,
    RequestKind,
    RequestStatus,
)
from sdlc_contract.plan import PlanDoc
from sdlc_contract.states import InvalidTransition, RunStatus, Stage
from sdlc_control_plane.core.approvals import ApprovalService, InvalidDecision, NotPending, to_decision, to_request
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.models import Artifact, AuditEvent, WorkItem
from sdlc_control_plane.db.session import session_scope

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
D = Decision
PLAN_OPTIONS = (D.APPROVE, D.EDIT, D.REQUEST_CHANGES, D.REJECT)
GOOD_PLAN = {
    "title": "Add greeting",
    "tasks": [{"id": "T-1", "title": "endpoint"}],
    "acceptance_criteria": [{"id": "AC-1", "text": "GET /hello returns hi"}],
}


def _running(s: Session) -> int:
    svc = RunService(s, clock=lambda: T0)
    url = f"file:///r{len(s.scalars(select(WorkItem.id)).all())}.git"
    repo = svc.create_repository(
        name="r", url=url, stack="java", build_tool=None, autonomy_level="supervised", config={}, actor="me"
    )
    rid = svc.create_run(repository_id=repo.id, base_branch="main", request_text="x", actor="me").id
    svc.transition(rid, RunStatus.RUNNING, actor="system")
    return rid


def _approvals(s: Session) -> ApprovalService:
    return ApprovalService(s, clock=lambda: T0)


def _request(kind: RequestKind = RequestKind.PLAN, **kw: object) -> HumanRequest:
    defaults: dict[str, object] = {
        RequestKind.PLAN: {"stage": Stage.PLAN, "options": PLAN_OPTIONS},
        RequestKind.PRE_PR: {"stage": Stage.PR, "options": (D.APPROVE, D.REQUEST_CHANGES, D.ABORT)},
        RequestKind.QUESTION: {"stage": Stage.IMPLEMENT, "options": (D.ANSWER, D.ABORT), "question": "which?"},
        RequestKind.ESCALATION: {"stage": Stage.BUILD, "options": (D.RETRY, D.ABORT)},
    }[kind]  # type: ignore[assignment]
    args = {**defaults, **kw}  # type: ignore[dict-item]
    return HumanRequest(kind=kind, summary=f"{kind} please", **args)  # type: ignore[arg-type]


def _create(factory: sessionmaker[Session], kind: RequestKind = RequestKind.PLAN, **kw: object) -> tuple[int, int]:
    with session_scope(factory) as s:
        rid = _running(s)
        req = _approvals(s).create(rid, _request(kind, **kw), expires_in=timedelta(hours=24))
        return rid, req.id


def _status(factory: sessionmaker[Session], rid: int) -> RunStatus:
    with session_scope(factory) as s:
        return RunStatus(RunService(s).get_run(rid).status)


@pytest.mark.parametrize(
    ("kind", "wait"),
    [
        (RequestKind.PLAN, RunStatus.AWAITING_APPROVAL),
        (RequestKind.QUESTION, RunStatus.AWAITING_INPUT),
        (RequestKind.ESCALATION, RunStatus.ESCALATED),
    ],
)
def test_create_moves_run_to_wait_state(
    session_factory: sessionmaker[Session], kind: RequestKind, wait: RunStatus
) -> None:
    rid, req_id = _create(session_factory, kind)
    assert _status(session_factory, rid) is wait
    with session_scope(session_factory) as s:
        row = _approvals(s).list(status=RequestStatus.PENDING, run_id=rid, limit=10)[0]
        assert (row.id, row.expires_at.replace(tzinfo=UTC)) == (req_id, T0 + timedelta(hours=24))
        assert to_request(row) == _request(kind)
        # A second request while the run already waits is refused.
        with pytest.raises(InvalidTransition):
            _approvals(s).create(rid, _request(kind), expires_in=timedelta(hours=1))


def test_decide_approve_resumes_run_and_audits(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _running(s)
        s.add(Artifact(run_id=rid, name="plan.json", version=2, storage_ref="x", sha256="a" * 64))
        req = _approvals(s).create(
            rid,
            _request(artifacts=(("plan.json", 2),), checkpoint_sha="c" * 40),
            expires_in=timedelta(hours=1),
        )
        req_id = req.id
    with session_scope(session_factory) as s:
        row = _approvals(s).decide(req_id, HumanDecision(D.APPROVE, comment="ok"), actor="me")
        assert (row.status, row.decided_by, row.decision) == ("decided", "me", "approve")
    assert _status(session_factory, rid) is RunStatus.RUNNING
    with session_scope(session_factory) as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "approval.decided")).one()
        assert event.actor == "me"
        assert event.payload["checkpoint_sha"] == "c" * 40
        assert event.payload["artifacts"] == [{"name": "plan.json", "version": 2, "sha256": "a" * 64}]
        assert (event.payload["run_id"], event.payload["kind"], event.payload["decision"]) == (rid, "plan", "approve")
        reply = _approvals(s).reply(rid, req_id)
        assert reply.status is RequestStatus.DECIDED
        assert reply.decision == HumanDecision(D.APPROVE, comment="ok", actor="me")


def test_decide_reject_cancels_run(session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _create(session_factory)
    with session_scope(session_factory) as s:
        _approvals(s).decide(req_id, HumanDecision(D.REJECT, comment="no"), actor="me")
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(rid)
        assert (run.status, run.error) == (RunStatus.CANCELLED, "reject by me: no")
        assert _approvals(s).reply(rid, req_id).decision == HumanDecision(D.REJECT, comment="no", actor="me")


def test_decide_rejects_option_not_offered(session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _create(session_factory, RequestKind.PRE_PR)
    with session_scope(session_factory) as s, pytest.raises(InvalidDecision, match="edit is not offered"):
        _approvals(s).decide(req_id, HumanDecision(D.EDIT, plan=GOOD_PLAN), actor="me")
    assert _status(session_factory, rid) is RunStatus.AWAITING_APPROVAL
    with session_scope(session_factory) as s:
        assert _approvals(s).reply(rid, req_id).status is RequestStatus.PENDING


def test_decide_validates_reentry_and_plan(session_factory: sessionmaker[Session]) -> None:
    _, pre_pr = _create(session_factory, RequestKind.PRE_PR)
    with session_scope(session_factory) as s, pytest.raises(InvalidDecision, match="re-entry stage"):
        _approvals(s).decide(pre_pr, HumanDecision(D.REQUEST_CHANGES, reentry_stage=Stage.SONAR), actor="me")
    with session_scope(session_factory) as s, pytest.raises(InvalidDecision, match="re-entry stage"):
        _approvals(s).decide(pre_pr, HumanDecision(D.APPROVE, reentry_stage=Stage.PLAN), actor="me")
    _, plan = _create(session_factory)
    with session_scope(session_factory) as s, pytest.raises(InvalidDecision, match="invalid plan"):
        _approvals(s).decide(plan, HumanDecision(D.EDIT, plan={"title": "x"}), actor="me")
    with session_scope(session_factory) as s, pytest.raises(InvalidDecision, match="invalid plan"):
        _approvals(s).decide(plan, HumanDecision(D.EDIT), actor="me")
    _, question = _create(session_factory, RequestKind.QUESTION)
    with session_scope(session_factory) as s, pytest.raises(InvalidDecision, match="answer"):
        _approvals(s).decide(question, HumanDecision(D.ANSWER, answer="  "), actor="me")
    # Valid forms of the same decisions.
    with session_scope(session_factory) as s:
        svc = _approvals(s)
        row = svc.decide(pre_pr, HumanDecision(D.REQUEST_CHANGES), actor="me")
        assert row.reentry_stage is None  # no suggestion on this request: the worker picks its default
        edited = svc.decide(plan, HumanDecision(D.EDIT, plan=GOOD_PLAN), actor="me")
        assert to_decision(edited).plan == PlanDoc.model_validate(GOOD_PLAN).model_dump()
        answered = svc.decide(question, HumanDecision(D.ANSWER, answer="the first"), actor="me")
        assert to_decision(answered).answer == "the first"


def test_decide_uses_suggested_reentry_and_keeps_inline_comments(session_factory: sessionmaker[Session]) -> None:
    _, req_id = _create(session_factory, RequestKind.PRE_PR, suggested_reentry=Stage.IMPLEMENT)
    comments = (InlineComment("rename", file="src/A.java", line=3), InlineComment("too vague", criterion="AC-1"))
    with session_scope(session_factory) as s:
        row = _approvals(s).decide(req_id, HumanDecision(D.REQUEST_CHANGES, inline_comments=comments), actor="me")
        assert to_decision(row) == HumanDecision(
            D.REQUEST_CHANGES, reentry_stage=Stage.IMPLEMENT, inline_comments=comments, actor="me"
        )


def test_decide_twice_conflicts(session_factory: sessionmaker[Session]) -> None:
    _, req_id = _create(session_factory)
    with session_scope(session_factory) as s:
        _approvals(s).decide(req_id, HumanDecision(D.APPROVE), actor="me")
    with session_scope(session_factory) as s, pytest.raises(NotPending):
        _approvals(s).decide(req_id, HumanDecision(D.REJECT), actor="me")


def test_expire_due_parks_run(session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _create(session_factory, RequestKind.QUESTION)
    with session_scope(session_factory) as s:
        assert _approvals(s).expire_due(T0 + timedelta(hours=23)) == []
        assert _approvals(s).expire_due(T0 + timedelta(hours=25)) == [req_id]
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(rid)
        assert (run.status, run.error) == (RunStatus.PARKED, f"approval {req_id} expired")
        assert _approvals(s).reply(rid, req_id).status is RequestStatus.EXPIRED
    with session_scope(session_factory) as s, pytest.raises(NotPending):
        _approvals(s).decide(req_id, HumanDecision(D.ANSWER, answer="late"), actor="me")


def test_reply_cancelled_when_run_ended(session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _create(session_factory)
    with session_scope(session_factory) as s:
        RunService(s).transition(rid, RunStatus.CANCELLED, actor="me")
    with session_scope(session_factory) as s:
        assert _approvals(s).reply(rid, req_id).status is RequestStatus.CANCELLED
    with session_scope(session_factory) as s, pytest.raises(NotPending):
        _approvals(s).decide(req_id, HumanDecision(D.APPROVE), actor="me")


def test_record_pr_sets_pr_open(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _running(s)
        RunService(s).record_pr(rid, number=7, url="http://localhost:3000/sdlc/r/pulls/7", actor="worker")
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(rid)
        assert run.status == RunStatus.PR_OPEN
        wi = s.get(WorkItem, run.job.work_item_id)
        assert wi is not None and (wi.pr_id, wi.pr_url) == ("7", "http://localhost:3000/sdlc/r/pulls/7")
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "pr.opened")).one()
        assert event.payload == {"run_id": rid, "number": 7, "url": "http://localhost:3000/sdlc/r/pulls/7"}


def test_audit_artifact_sha_matches_content(session_factory: sessionmaker[Session]) -> None:
    """The audit records what the human saw: the sha256 of the stored artifact, or None if it is missing."""
    with session_scope(session_factory) as s:
        rid = _running(s)
        sha = hashlib.sha256(b"diff").hexdigest()
        s.add(Artifact(run_id=rid, name="diff.patch", version=1, storage_ref="x", sha256=sha))
        req = _approvals(s).create(
            rid,
            _request(RequestKind.PRE_PR, artifacts=(("diff.patch", 1), ("pr.md", 1))),
            expires_in=timedelta(hours=1),
        )
        _approvals(s).decide(req.id, HumanDecision(D.APPROVE), actor="me")
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "approval.decided")).one()
        assert event.payload["artifacts"] == [
            {"name": "diff.patch", "version": 1, "sha256": sha},
            {"name": "pr.md", "version": 1, "sha256": None},
        ]
