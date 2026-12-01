from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import InvalidTransition, RunStatus, Stage
from sdlc_control_plane.core.runs import DuplicateRepository, NotFound, RunService
from sdlc_control_plane.db.models import AuditEvent
from sdlc_control_plane.db.session import session_scope

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def svc(session: Session) -> RunService:
    return RunService(session, clock=lambda: T0)


def _repo(s: Session, url: str = "file:///r.git") -> int:
    return (
        svc(s)
        .create_repository(
            name="r", url=url, stack="java", build_tool="gradle", autonomy_level="supervised", config={}, actor="me"
        )
        .id
    )


def _run(s: Session) -> int:
    return svc(s).create_run(repository_id=_repo(s), base_branch="main", request_text="add x", actor="me").id


def _audits(s: Session) -> list[AuditEvent]:
    return list(s.scalars(select(AuditEvent).order_by(AuditEvent.id)))


def test_create_run_queues_with_job_and_work_item(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        run = svc(s).get_run(_run(s))
        assert run.status == RunStatus.QUEUED
        assert run.job.kind == "initial"
        assert run.job.entry_stage == "plan"
        assert run.job.status == RunStatus.QUEUED
        assert run.job.work_item.base_branch == "main"
        created = [a for a in _audits(s) if a.action == "run.created"]
        assert len(created) == 1
        assert created[0].actor == "me"
        assert created[0].target == f"run:{run.id}"


def test_create_run_unknown_repository(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s, pytest.raises(NotFound):
        svc(s).create_run(repository_id=999, base_branch="main", request_text="x", actor="me")


def test_duplicate_repository_url(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        _repo(s)
        with pytest.raises(DuplicateRepository):
            _repo(s)


def test_transition_sets_timestamps_and_job_status(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        run = svc(s).transition(rid, RunStatus.RUNNING, actor="system")
        assert run.started_at is not None
        assert run.ended_at is None
        svc(s).start_stage(rid, Stage.PLAN)
        run = svc(s).transition(rid, RunStatus.DONE, actor="worker")
        assert run.ended_at is not None
        assert run.current_stage is None
        assert run.job.status == "DONE"


def test_transition_writes_audit(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        svc(s).transition(rid, RunStatus.RUNNING, actor="system")
        last = _audits(s)[-1]
        assert last.action == "run.transition"
        assert last.actor == "system"
        assert last.payload == {"from": "QUEUED", "to": "RUNNING"}


def test_invalid_transition_changes_nothing(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        svc(s).transition(rid, RunStatus.CANCELLED, actor="me")
        before = len(_audits(s))
        with pytest.raises(InvalidTransition):
            svc(s).transition(rid, RunStatus.DONE, actor="worker", error="late")
        s.flush()
        run = svc(s).get_run(rid)
        assert run.status == RunStatus.CANCELLED
        assert run.job.status == RunStatus.CANCELLED
        assert run.error is None
        assert len(_audits(s)) == before


def test_stage_attempts_increment(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        service = svc(s)
        service.transition(rid, RunStatus.RUNNING, actor="system")
        service.start_stage(rid, Stage.BUILD)
        first = service.finish_stage(rid, Stage.BUILD, passed=False, summary="red", checkpoint_sha=None)
        service.start_stage(rid, Stage.BUILD)
        second = service.finish_stage(rid, Stage.BUILD, passed=True, summary=None, checkpoint_sha="abc")
        assert (first.attempt, first.status, first.summary) == (1, "failed", "red")
        assert (second.attempt, second.status, second.checkpoint_sha) == (2, "passed", "abc")
        assert second.ended_at is not None
        assert service.get_run(rid).current_stage == "build"


def test_start_stage_requires_running(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        with pytest.raises(InvalidTransition):
            svc(s).start_stage(rid, Stage.PLAN)


def test_finish_stage_without_start(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        svc(s).transition(rid, RunStatus.RUNNING, actor="system")
        with pytest.raises(ValueError):
            svc(s).finish_stage(rid, Stage.PLAN, passed=True, summary=None, checkpoint_sha=None)


def test_heartbeat_sets_time(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        svc(s).heartbeat(rid)
        hb = svc(s).get_run(rid).heartbeat_at
        assert hb is not None
        assert hb.replace(tzinfo=UTC) == T0


def test_create_run_sets_run_branch(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        run = svc(s).get_run(_run(s))
        assert run.job.work_item.branch == f"agent/wi-{run.job.work_item.id}"


def test_terminal_transition_closes_open_stage(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        service = svc(s)
        service.transition(rid, RunStatus.RUNNING, actor="system")
        service.start_stage(rid, Stage.PLAN)
        service.transition(rid, RunStatus.FAILED, actor="system")
        (result,) = service.get_run(rid).stage_results
        assert result.status == "failed"
        assert result.ended_at is not None
        assert result.summary == "run ended: FAILED"


def test_follow_up_job(session_factory: sessionmaker[Session]) -> None:
    from sdlc_control_plane.core.runs import JobQueued

    with session_scope(session_factory) as s:
        rid = _run(s)
        service = svc(s)
        first = service.get_run(rid)
        service.transition(rid, RunStatus.RUNNING, actor="system")
        service.transition(rid, RunStatus.DONE, actor="worker")
        wi = first.job.work_item_id
        follow = service.create_follow_up(wi, request_text="add y", entry_stage=Stage.TESTS, actor="me")
        assert follow.status == RunStatus.QUEUED
        assert follow.job.kind == "follow_up"
        assert follow.job.entry_stage == "tests"
        assert follow.job.work_item_id == wi
        assert follow.job.request_text == "add y"
        assert any(a.action == "job.created" for a in _audits(s))
        with pytest.raises(JobQueued):
            service.create_follow_up(wi, request_text="again", actor="me")
        with pytest.raises(ValueError):
            service.create_follow_up(wi, request_text="x", entry_stage=Stage.SONAR, actor="me")
        with pytest.raises(NotFound):
            service.create_follow_up(999, request_text="x", actor="me")


def test_follow_up_refused_while_initial_queued(session_factory: sessionmaker[Session]) -> None:
    from sdlc_control_plane.core.runs import JobQueued

    with session_scope(session_factory) as s:
        rid = _run(s)
        wi = svc(s).get_run(rid).job.work_item_id
        with pytest.raises(JobQueued):
            svc(s).create_follow_up(wi, request_text="x", actor="me")
