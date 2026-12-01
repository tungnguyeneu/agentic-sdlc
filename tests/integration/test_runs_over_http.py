from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.client import ControlPlaneClient
from sdlc_contract.states import RunStatus
from sdlc_control_plane.db.models import ApprovalRequest
from sdlc_control_plane.db.session import session_scope
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.wiring import build_worker
from tests.control_plane.launcher.helpers import load, queue_run, remote_url
from tests.integration.harness import dummy_worker, run_over_http
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote


def test_inline_run_reaches_done(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = queue_run(session_factory, remote_url(tmp_path))
    assert run_over_http(rid, session_factory, tmp_path, dummy_worker(tmp_path)) is RunStatus.DONE
    run = load(session_factory, rid)
    assert run.status == RunStatus.DONE
    assert len(run.stage_results) == 9
    assert {r.status for r in run.stage_results} == {"passed"}
    assert all(r.checkpoint_sha is not None and len(r.checkpoint_sha) == 40 for r in run.stage_results)
    assert run.current_stage is None
    assert run.job.status == "DONE"


def test_escalated_run_state(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = queue_run(session_factory)

    def escalate(run_id: int, client: ControlPlaneClient) -> RunStatus:
        client.finish_run(run_id, RunStatus.ESCALATED, error="style: 1 violation(s)")
        return RunStatus.ESCALATED

    assert run_over_http(rid, session_factory, tmp_path, escalate) is RunStatus.ESCALATED
    run = load(session_factory, rid)
    assert (run.status, run.job.status, run.error) == (RunStatus.ESCALATED, "ESCALATED", "style: 1 violation(s)")


def test_default_worker_runs_real_gates(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    """Without gradlew the build gate fails until the retry cap escalates the run; the worker waits for a human,
    who aborts it."""
    from concurrent.futures import ThreadPoolExecutor

    from sdlc_contract.human import Decision, HumanDecision, RequestStatus
    from sdlc_control_plane.core.approvals import ApprovalService

    rid = queue_run(session_factory, make_remote(tmp_path / "remote", SAMPLE_FILES), autonomy="autonomous")
    worker = build_worker(WorkerSettings(work_dir=tmp_path / "work"))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run_over_http, rid, session_factory, tmp_path, worker)
        pending = _wait_for_pending(session_factory, rid)
        with session_scope(session_factory) as s:
            assert (pending.kind, pending.payload["summary"]) == ("escalation", "build wrapper missing: gradlew")
            ApprovalService(s).decide(pending.id, HumanDecision(Decision.ABORT), actor="me")
        status = future.result(timeout=30)
    assert status is RunStatus.CANCELLED
    run = load(session_factory, rid)
    assert run.error == "abort by me"
    with session_scope(session_factory) as s:
        assert ApprovalService(s).list(RequestStatus.PENDING, rid, 10) == []
    builds = [r for r in run.stage_results if r.stage == "build"]
    assert [r.status for r in builds] == ["failed"] * 4
    feedback = sorted(p.name for p in (tmp_path / "work" / "artifacts" / str(rid)).iterdir())
    assert feedback == ["feedback-1.md", "feedback-2.md", "feedback-3.md", "feedback-4.md"]


def _wait_for_pending(factory: sessionmaker[Session], run_id: int, timeout_s: float = 30) -> "ApprovalRequest":
    import time

    from sdlc_contract.human import RequestStatus
    from sdlc_control_plane.core.approvals import ApprovalService

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with session_scope(factory) as s:
            rows = ApprovalService(s).list(RequestStatus.PENDING, run_id, 1)
            if rows:
                s.expunge(rows[0])
                return rows[0]
        time.sleep(0.05)
    raise AssertionError(f"no pending request for run {run_id}")
