import hashlib
import threading
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.core.runs import RunService
from app.core.settings import Settings
from app.core.states import InvalidTransition, RunStatus
from app.db.models import ApprovalRequest, Artifact
from app.db.session import session_scope
from app.launcher.inprocess import InProcessLauncher, default_worker_fn, run_inline
from app.launcher.inprocess_client import InProcessControlPlaneClient
from app.scm.base import PullRequest
from app.worker.client import ControlPlaneClient
from tests.launcher.helpers import claimed_run, load, queue_run, real_worker, remote_url
from tests.workspace.gitrepo import SAMPLE_FILES, make_remote


def test_inline_run_reaches_done(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = queue_run(session_factory, remote_url(tmp_path))
    assert (
        run_inline(rid, session_factory, real_worker(tmp_path), artifact_dir=tmp_path / "artifacts") is RunStatus.DONE
    )
    run = load(session_factory, rid)
    assert run.status == RunStatus.DONE
    assert len(run.stage_results) == 9
    assert {r.status for r in run.stage_results} == {"passed"}
    assert all(r.checkpoint_sha is not None and len(r.checkpoint_sha) == 40 for r in run.stage_results)
    assert run.current_stage is None
    assert run.job.status == "DONE"


def test_launcher_runs_in_thread(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory, remote_url(tmp_path))
    launcher = InProcessLauncher(
        session_factory, max_parallel=2, worker_fn=real_worker(tmp_path), artifact_dir=tmp_path / "artifacts"
    )
    launcher.launch(rid)
    launcher.shutdown(wait=True)
    assert load(session_factory, rid).status == RunStatus.DONE


def _crash(run_id: int, client: ControlPlaneClient) -> RunStatus:
    raise RuntimeError("kaboom")


def test_launcher_marks_crashed_worker_failed(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    launcher = InProcessLauncher(session_factory, max_parallel=1, worker_fn=_crash, artifact_dir=tmp_path / "artifacts")
    launcher.launch(rid)
    launcher.shutdown(wait=True)
    run = load(session_factory, rid)
    assert run.status == RunStatus.FAILED
    assert run.error == "RuntimeError: kaboom"


def test_launcher_capacity(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    release = threading.Event()

    def blocking(run_id: int, client: ControlPlaneClient) -> RunStatus:
        release.wait(5)
        return RunStatus.DONE

    launcher = InProcessLauncher(
        session_factory, max_parallel=1, worker_fn=blocking, artifact_dir=tmp_path / "artifacts"
    )
    assert launcher.has_capacity()
    launcher.launch(1)
    assert not launcher.has_capacity()
    release.set()
    launcher.shutdown(wait=True)
    assert launcher.has_capacity()


def test_client_finish_on_cancelled_run_raises(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    with session_scope(session_factory) as s:
        RunService(s).transition(rid, RunStatus.CANCELLED, actor="me")
    client = InProcessControlPlaneClient(session_factory, artifact_dir=Path("/nonexistent"))
    with pytest.raises(InvalidTransition):
        client.finish_run(rid, RunStatus.DONE)
    assert load(session_factory, rid).status == RunStatus.CANCELLED


def test_put_artifact_and_finish_validation(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    client = InProcessControlPlaneClient(session_factory, artifact_dir=tmp_path / "artifacts")
    client.put_artifact(rid, "feedback-1.md", b"# Feedback 1\n")
    path = tmp_path / "artifacts" / str(rid) / "feedback-1.md"
    assert path.read_bytes() == b"# Feedback 1\n"
    with session_scope(session_factory) as s:
        row = s.query(Artifact).filter_by(run_id=rid).one()
        assert (row.name, row.version, row.storage_ref) == ("feedback-1.md", 1, str(path))
        assert row.sha256 == hashlib.sha256(b"# Feedback 1\n").hexdigest()
    for bad in ("../x", ".hidden", "a/b", "", "x" * 101):
        with pytest.raises(ValueError):
            client.put_artifact(rid, bad, b"")
    for status in (RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.CANCELLED):
        with pytest.raises(ValueError):
            client.finish_run(rid, status)
    assert load(session_factory, rid).status == RunStatus.RUNNING


def test_escalated_run_state(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = queue_run(session_factory)

    def escalate(run_id: int, client: ControlPlaneClient) -> RunStatus:
        client.finish_run(run_id, RunStatus.ESCALATED, error="style: 1 violation(s)")
        return RunStatus.ESCALATED

    assert run_inline(rid, session_factory, escalate, artifact_dir=tmp_path / "a") is RunStatus.ESCALATED
    run = load(session_factory, rid)
    assert (run.status, run.job.status, run.error) == (RunStatus.ESCALATED, "ESCALATED", "style: 1 violation(s)")


def test_default_worker_runs_real_gates(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    """Without gradlew the build gate fails until the retry cap escalates the run; the worker waits for a human,
    who aborts it."""
    from concurrent.futures import ThreadPoolExecutor

    from app.core.approvals import ApprovalService
    from app.core.human import Decision, HumanDecision, RequestStatus

    rid = queue_run(session_factory, make_remote(tmp_path / "remote", SAMPLE_FILES), autonomy="autonomous")
    settings = Settings(_env_file=None, work_dir=tmp_path / "work")
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            run_inline, rid, session_factory, default_worker_fn(settings), artifact_dir=tmp_path / "work" / "artifacts"
        )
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


def test_default_worker_fn_wires_review_and_sonar_skip(tmp_path: Path) -> None:
    import functools

    from app.core.settings import Settings
    from app.core.states import Stage
    from tests.worker.test_agent_stages import _ctx

    off = default_worker_fn(Settings(_env_file=None, llm_model=None, sonar_url=None, work_dir=tmp_path))
    assert isinstance(off, functools.partial)
    assert off.keywords["handlers"] is None and off.keywords["triage"] is None
    gates = off.keywords["gate_runner"]
    assert gates(Stage.SONAR, _ctx(tmp_path, Stage.SONAR)).summary == "sonar: skipped (SDLC_SONAR_URL not set)"
    assert gates(Stage.REVIEW, _ctx(tmp_path, Stage.REVIEW)).summary == "review: skipped (agent stages off)"
    on = default_worker_fn(
        Settings(_env_file=None, llm_model="m", sonar_url="http://127.0.0.1:9000", work_dir=tmp_path)
    )
    assert isinstance(on, functools.partial)
    assert Stage.REVIEW in on.keywords["handlers"] and on.keywords["triage"] is not None


def test_put_artifact_versions(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    client = InProcessControlPlaneClient(session_factory, artifact_dir=tmp_path / "artifacts")
    assert client.put_artifact(rid, "plan.json", b"{}") == 1
    assert client.put_artifact(rid, "plan.json", b'{"v": 2}') == 2
    assert client.put_artifact(rid, "other.md", b"x") == 1
    v1 = tmp_path / "artifacts" / str(rid) / "plan.json"
    v2 = tmp_path / "artifacts" / str(rid) / "v2" / "plan.json"
    assert (v1.read_bytes(), v2.read_bytes()) == (b"{}", b'{"v": 2}')
    with session_scope(session_factory) as s:
        rows = s.query(Artifact).filter_by(run_id=rid, name="plan.json").order_by(Artifact.version).all()
        assert [(r.version, r.storage_ref) for r in rows] == [(1, str(v1)), (2, str(v2))]


def test_get_job_carries_autonomy(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    client = InProcessControlPlaneClient(session_factory, artifact_dir=Path("/nonexistent"))
    assert client.get_job(rid).autonomy == "supervised"
    with session_scope(session_factory) as s:
        RunService(s).get_run(rid).job.work_item.repository.autonomy_level = "autonomous"
    assert client.get_job(rid).autonomy == "autonomous"


def test_inprocess_request_and_reply(session_factory: sessionmaker[Session]) -> None:
    import time

    from app.core.approvals import ApprovalService
    from app.core.human import Decision, HumanDecision, HumanRequest, RequestKind, RequestStatus
    from app.core.states import Stage

    rid = claimed_run(session_factory)
    client = InProcessControlPlaneClient(session_factory, artifact_dir=Path("/nonexistent"))
    request = HumanRequest(RequestKind.PLAN, Stage.PLAN, "plan", (Decision.APPROVE,))
    req_id = client.request_human(rid, request)
    assert load(session_factory, rid).status == RunStatus.AWAITING_APPROVAL
    assert client.human_reply(rid, req_id, wait_s=0).status is RequestStatus.PENDING

    def decide_later() -> None:
        time.sleep(0.2)
        with session_scope(session_factory) as s:
            ApprovalService(s).decide(req_id, HumanDecision(Decision.APPROVE), actor="me")

    threading.Thread(target=decide_later).start()
    started = time.monotonic()
    reply = client.human_reply(rid, req_id, wait_s=2)
    assert time.monotonic() - started < 1
    assert reply.status is RequestStatus.DECIDED
    assert reply.decision == HumanDecision(Decision.APPROVE, actor="me")
    assert load(session_factory, rid).status == RunStatus.RUNNING


class _FakeScm:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []

    def create_or_update_pr(self, repo_url: str, *, head: str, base: str, title: str, body: str) -> "PullRequest":
        self.calls.append((repo_url, head, base, title, body))
        return PullRequest(5, "http://localhost:3000/sdlc/r/pulls/5")


def test_inprocess_open_pr_host_check_and_record(session_factory: sessionmaker[Session]) -> None:
    scm = _FakeScm()
    off_host = claimed_run(session_factory)  # repository file:///r.git
    on_host = queue_run(session_factory, url="http://localhost:3000/sdlc/r.git")
    with session_scope(session_factory) as s:
        RunService(s).transition(on_host, RunStatus.RUNNING, actor="system")
    client = InProcessControlPlaneClient(
        session_factory, artifact_dir=Path("/nonexistent"), scm=lambda: scm, git_base_url="http://localhost:3000/"
    )
    # A repository outside the configured Git host gets no PR (like no API token), never an error after the push.
    assert client.open_pr(off_host, title="t", body="b") is None
    assert load(session_factory, off_host).status == RunStatus.RUNNING
    assert client.open_pr(on_host, title="Add x", body="body") == "http://localhost:3000/sdlc/r/pulls/5"
    assert scm.calls == [("http://localhost:3000/sdlc/r.git", f"agent/wi-{on_host}", "main", "Add x", "body")]
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(on_host)
        assert (run.status, run.job.work_item.pr_url) == (RunStatus.PR_OPEN, "http://localhost:3000/sdlc/r/pulls/5")
    no_scm = InProcessControlPlaneClient(session_factory, artifact_dir=Path("/nonexistent"))
    assert no_scm.open_pr(off_host, title="t", body="b") is None
    sneaky = InProcessControlPlaneClient(
        session_factory, artifact_dir=Path("/nonexistent"), scm=lambda: scm, git_base_url="http://localhost:3000"
    )
    with session_scope(session_factory) as s:
        RunService(s).get_run(off_host).job.work_item.repository.url = "http://localhost:30000/sdlc/r.git"
    assert sneaky.open_pr(off_host, title="t", body="b") is None
    assert len(scm.calls) == 1


def _wait_for_pending(factory: sessionmaker[Session], run_id: int, timeout_s: float = 30) -> "ApprovalRequest":
    import time

    from app.core.approvals import ApprovalService
    from app.core.human import RequestStatus

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with session_scope(factory) as s:
            rows = ApprovalService(s).list(RequestStatus.PENDING, run_id, 1)
            if rows:
                s.expunge(rows[0])
                return rows[0]
        time.sleep(0.05)
    raise AssertionError(f"no pending request for run {run_id}")


def test_log_writes_row(session_factory: sessionmaker[Session]) -> None:
    from app.core.states import Stage
    from app.db.models import LogLine

    rid = claimed_run(session_factory)
    client = InProcessControlPlaneClient(session_factory, artifact_dir=Path("/nonexistent"))
    client.log(rid, Stage.PLAN, "INFO", "x" * 5000)
    client.log(rid, None, "warning", "no stage")
    with session_scope(session_factory) as s:
        rows = s.query(LogLine).filter_by(run_id=rid).order_by(LogLine.id).all()
        assert [(r.stage, r.level, len(r.text)) for r in rows] == [("plan", "info", 4000), (None, "warning", 8)]


def test_get_job_carries_kind(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    client = InProcessControlPlaneClient(session_factory, artifact_dir=Path("/nonexistent"))
    assert client.get_job(rid).kind == "initial"
    with session_scope(session_factory) as s:
        service = RunService(s)
        service.transition(rid, RunStatus.DONE, actor="worker")
        wi = service.get_run(rid).job.work_item_id
        follow = service.create_follow_up(wi, request_text="more", actor="me").id
    job = client.get_job(follow)
    assert (job.kind, job.request_text, job.work_item_id) == ("follow_up", "more", wi)
