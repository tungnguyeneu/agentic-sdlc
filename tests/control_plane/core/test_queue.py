from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import InvalidTransition, RunStatus
from sdlc_control_plane.core.queue import WorkItemBusy, claim_next_run, claim_run, recover_on_startup, recover_stale
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.models import Job, Run
from sdlc_control_plane.db.session import make_engine, make_session_factory, session_scope

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _repo(s: Session) -> int:
    return (
        RunService(s)
        .create_repository(
            name="r",
            url="file:///r.git",
            stack="java",
            build_tool=None,
            autonomy_level="supervised",
            config={},
            actor="me",
        )
        .id
    )


def _queue(s: Session, repo_id: int, at: datetime) -> int:
    return (
        RunService(s, clock=lambda: at)
        .create_run(repository_id=repo_id, base_branch="main", request_text="x", actor="me")
        .id
    )


def _status(s: Session, run_id: int) -> str:
    return RunService(s).get_run(run_id).status


def test_claim_oldest_first(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        repo = _repo(s)
        newer = _queue(s, repo, T0 + timedelta(minutes=1))
        older = _queue(s, repo, T0)
    with session_scope(session_factory) as s:
        run = claim_next_run(s, clock=lambda: T0)
        assert run is not None
        assert run.id == older
        assert run.status == RunStatus.RUNNING
        assert run.heartbeat_at is not None
        assert _status(s, newer) == RunStatus.QUEUED


def test_claim_empty_queue_returns_none(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        assert claim_next_run(s) is None


def test_claim_skips_work_item_with_active_run(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        first = RunService(s).get_run(_queue(s, _repo(s), T0))
        job2 = Job(
            work_item_id=first.job.work_item_id, kind="follow_up", request_text="y", entry_stage="plan", status="QUEUED"
        )
        s.add(job2)
        s.flush()
        s.add(Run(job_id=job2.id, status="QUEUED"))
    with session_scope(session_factory) as s:
        claimed = claim_next_run(s)
        assert claimed is not None
        assert claimed.id == first.id
    with session_scope(session_factory) as s:
        assert claim_next_run(s) is None


def test_claim_run_specific_and_not_queued(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _queue(s, _repo(s), T0)
    with session_scope(session_factory) as s:
        assert claim_run(s, rid).status == RunStatus.RUNNING
    with session_scope(session_factory) as s, pytest.raises(InvalidTransition):
        claim_run(s, rid)


def test_recover_on_startup_interrupts_active_only(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        repo = _repo(s)
        running, escalated, queued, done = (_queue(s, repo, T0) for _ in range(4))
        svc = RunService(s)
        for rid in (running, escalated, done):
            svc.transition(rid, RunStatus.RUNNING, actor="system")
        svc.transition(escalated, RunStatus.ESCALATED, actor="worker")
        svc.transition(done, RunStatus.DONE, actor="worker")
    with session_scope(session_factory) as s:
        assert recover_on_startup(s) == [running, escalated]
    with session_scope(session_factory) as s:
        assert _status(s, running) == RunStatus.INTERRUPTED
        assert RunService(s).get_run(running).error == "control plane restarted"
        # ESCALATED: its worker waits for the human (M6), so a restart interrupts it like any waiting run.
        assert _status(s, escalated) == RunStatus.INTERRUPTED
        assert _status(s, queued) == RunStatus.QUEUED
        assert _status(s, done) == RunStatus.DONE


def test_recover_stale(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        repo = _repo(s)
        stale, fresh = _queue(s, repo, T0), _queue(s, repo, T0)
        claim_run(s, stale, clock=lambda: T0 - timedelta(minutes=10))
        claim_run(s, fresh, clock=lambda: T0 - timedelta(minutes=1))
    with session_scope(session_factory) as s:
        assert recover_stale(s, now=T0, stale_after=timedelta(minutes=5)) == [stale]
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(stale)
        assert run.status == RunStatus.INTERRUPTED
        assert run.error == "heartbeat lost"
        assert _status(s, fresh) == RunStatus.RUNNING


def test_escalated_waiting_run_recovered(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _queue(s, _repo(s), T0)
        claim_run(s, rid, clock=lambda: T0 - timedelta(minutes=10))
        RunService(s).transition(rid, RunStatus.ESCALATED, actor="worker", error="style: 1 violation(s)")
    with session_scope(session_factory) as s:
        assert recover_stale(s, now=T0, stale_after=timedelta(minutes=5)) == [rid]
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(rid)
        assert (run.status, run.error) == (RunStatus.INTERRUPTED, "heartbeat lost")


@pytest.mark.postgres
def test_skip_locked_concurrent_claims(pg_url: str) -> None:
    engine = make_engine(pg_url)
    factory = make_session_factory(engine)
    try:
        with session_scope(factory) as s:
            repo = _repo(s)
            _queue(s, repo, T0)
            _queue(s, repo, T0 + timedelta(seconds=1))
        a, b = factory(), factory()
        try:
            run_a = claim_next_run(a)
            run_b = claim_next_run(b)
            assert run_a is not None
            assert run_b is not None
            assert run_a.id != run_b.id
            assert claim_next_run(b) is None
        finally:
            a.rollback()
            b.rollback()
            a.close()
            b.close()
    finally:
        engine.dispose()


def _second_run_same_work_item(s: Session, first_run_id: int) -> int:
    first = RunService(s).get_run(first_run_id)
    job2 = Job(
        work_item_id=first.job.work_item_id, kind="follow_up", request_text="y", entry_stage="plan", status="QUEUED"
    )
    s.add(job2)
    s.flush()
    run2 = Run(job_id=job2.id, status="QUEUED")
    s.add(run2)
    s.flush()
    return run2.id


def test_claim_run_refuses_busy_work_item(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        first = _queue(s, _repo(s), T0)
        second = _second_run_same_work_item(s, first)
        claim_run(s, first)
    with session_scope(session_factory) as s, pytest.raises(WorkItemBusy):
        claim_run(s, second)
    with session_scope(session_factory) as s:
        assert _status(s, second) == RunStatus.QUEUED


@pytest.mark.postgres
def test_concurrent_claims_same_work_item(pg_url: str) -> None:
    engine = make_engine(pg_url)
    factory = make_session_factory(engine)
    try:
        with session_scope(factory) as s:
            first = _queue(s, _repo(s), T0)
            _second_run_same_work_item(s, first)
        a, b = factory(), factory()
        try:
            run_a = claim_next_run(a)
            assert run_a is not None
            assert claim_next_run(b) is None
        finally:
            a.rollback()
            b.rollback()
            a.close()
            b.close()
    finally:
        engine.dispose()
