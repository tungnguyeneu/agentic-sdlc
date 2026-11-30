import threading
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.core.runs import RunService
from app.core.states import InvalidTransition, RunStatus
from app.db.session import session_scope
from app.launcher.inprocess import InProcessLauncher, run_inline
from app.launcher.inprocess_client import InProcessControlPlaneClient
from app.worker.client import ControlPlaneClient
from tests.launcher.helpers import claimed_run, load, queue_run, real_worker, remote_url


def test_inline_run_reaches_done(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = queue_run(session_factory, remote_url(tmp_path))
    assert run_inline(rid, session_factory, real_worker(tmp_path)) is RunStatus.DONE
    run = load(session_factory, rid)
    assert run.status == RunStatus.DONE
    assert len(run.stage_results) == 9
    assert {r.status for r in run.stage_results} == {"passed"}
    assert all(r.checkpoint_sha is not None and len(r.checkpoint_sha) == 40 for r in run.stage_results)
    assert run.current_stage is None
    assert run.job.status == "DONE"


def test_launcher_runs_in_thread(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory, remote_url(tmp_path))
    launcher = InProcessLauncher(session_factory, max_parallel=2, worker_fn=real_worker(tmp_path))
    launcher.launch(rid)
    launcher.shutdown(wait=True)
    assert load(session_factory, rid).status == RunStatus.DONE


def _crash(run_id: int, client: ControlPlaneClient) -> RunStatus:
    raise RuntimeError("kaboom")


def test_launcher_marks_crashed_worker_failed(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    launcher = InProcessLauncher(session_factory, max_parallel=1, worker_fn=_crash)
    launcher.launch(rid)
    launcher.shutdown(wait=True)
    run = load(session_factory, rid)
    assert run.status == RunStatus.FAILED
    assert run.error == "RuntimeError: kaboom"


def test_launcher_capacity(session_factory: sessionmaker[Session]) -> None:
    release = threading.Event()

    def blocking(run_id: int, client: ControlPlaneClient) -> RunStatus:
        release.wait(5)
        return RunStatus.DONE

    launcher = InProcessLauncher(session_factory, max_parallel=1, worker_fn=blocking)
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
    client = InProcessControlPlaneClient(session_factory)
    with pytest.raises(InvalidTransition):
        client.finish_run(rid, RunStatus.DONE)
    assert load(session_factory, rid).status == RunStatus.CANCELLED
