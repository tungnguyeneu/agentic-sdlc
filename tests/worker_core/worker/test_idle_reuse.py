"""Idle worker reuse: after a DONE run the worker may take the next job of its work item (M9 design decision 8)."""

import functools
import threading
import time
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core.queue import claim_next_run
from app.core.runs import RunService
from app.db.session import session_scope
from app.launcher.inprocess_client import InProcessControlPlaneClient
from sdlc_contract.client import ControlPlaneClient
from sdlc_contract.states import RunStatus
from sdlc_worker.pipeline import run_worker
from sdlc_worker.publish import Publisher
from sdlc_worker.wiring import with_idle_reuse
from sdlc_worker.workspaces import local_workspace_factory
from tests.launcher.helpers import claimed_run, load, queue_run, remote_url


def _client(factory: sessionmaker[Session], tmp: Path | None = None) -> InProcessControlPlaneClient:
    return InProcessControlPlaneClient(factory, artifact_dir=(tmp or Path("/nonexistent")) / "artifacts")


def _run_one(tmp: Path) -> functools.partial[RunStatus]:
    workspaces = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    return functools.partial(
        run_worker, workspace_factory=workspaces, publisher=Publisher(username=None, token_file=None)
    )


def _work_item(factory: sessionmaker[Session], run_id: int) -> int:
    with session_scope(factory) as s:
        return RunService(s).get_run(run_id).job.work_item_id


def _first(factory: sessionmaker[Session], tmp: Path) -> int:
    rid = queue_run(factory, remote_url(tmp), autonomy="autonomous")
    with session_scope(factory) as s:
        from app.core.queue import claim_run

        claim_run(s, rid)
    return rid


def test_idle_worker_takes_next_job(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = _first(session_factory, tmp_path)
    wi = _work_item(session_factory, rid)
    followed: list[int] = []

    def queue_follow_up() -> None:
        deadline = time.monotonic() + 30
        while load(session_factory, rid).status != RunStatus.DONE and time.monotonic() < deadline:
            time.sleep(0.05)
        with session_scope(session_factory) as s:
            followed.append(RunService(s).create_follow_up(wi, request_text="more", actor="me").id)

    thread = threading.Thread(target=queue_follow_up)
    thread.start()
    worker = with_idle_reuse(_run_one(tmp_path), idle_s=3)
    status = worker(rid, _client(session_factory, tmp_path))
    thread.join()
    assert status is RunStatus.DONE
    assert load(session_factory, rid).status == RunStatus.DONE
    assert load(session_factory, followed[0]).status == RunStatus.DONE  # the same worker ran it, no dispatcher


def test_no_idle_reuse_by_default(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    calls: list[str] = []

    class Spy(InProcessControlPlaneClient):
        def next_run(self, run_id: int, *, wait_s: float) -> int | None:
            calls.append("next_run")
            return None

    rid = _first(session_factory, tmp_path)
    worker = with_idle_reuse(_run_one(tmp_path), idle_s=0)
    assert worker(rid, Spy(session_factory, artifact_dir=tmp_path / "artifacts")) is RunStatus.DONE
    assert calls == []


def test_idle_worker_gives_up_after_idle_time(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = _first(session_factory, tmp_path)
    started = time.monotonic()
    assert with_idle_reuse(_run_one(tmp_path), idle_s=1)(rid, _client(session_factory, tmp_path)) is RunStatus.DONE
    assert time.monotonic() - started >= 1


def test_idle_worker_fails_a_crashed_follow_up(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = _first(session_factory, tmp_path)
    wi = _work_item(session_factory, rid)
    runs: list[int] = []

    def run_one(run_id: int, client: ControlPlaneClient) -> RunStatus:
        runs.append(run_id)
        if len(runs) == 1:
            client.finish_run(run_id, RunStatus.DONE)
            with session_scope(session_factory) as s:
                RunService(s).create_follow_up(wi, request_text="more", actor="me")
            return RunStatus.DONE
        raise RuntimeError("boom")

    with session_scope(session_factory) as s:
        RunService(s).issue_worker_token(rid)
    status = with_idle_reuse(run_one, idle_s=2)(rid, _client(session_factory))
    assert status is RunStatus.FAILED
    follow = load(session_factory, runs[1])
    assert follow.status == RunStatus.FAILED and "boom" in (follow.error or "")


def test_next_run_same_work_item_only(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    other = queue_run(session_factory, "file:///other.git")
    with session_scope(session_factory) as s:
        RunService(s).transition(rid, RunStatus.DONE, actor="worker")
    assert _client(session_factory).next_run(rid, wait_s=0.2) is None
    assert load(session_factory, other).status == RunStatus.QUEUED


def test_next_run_vs_dispatcher(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    wi = _work_item(session_factory, rid)
    with session_scope(session_factory) as s:
        service = RunService(s)
        service.transition(rid, RunStatus.DONE, actor="worker")
        follow = service.create_follow_up(wi, request_text="more", actor="me").id
    with session_scope(session_factory) as s:  # the dispatcher's tick wins
        claimed = claim_next_run(s)
        assert claimed is not None and claimed.id == follow
    assert _client(session_factory).next_run(rid, wait_s=0) is None
    with session_scope(session_factory) as s:
        service = RunService(s)
        service.transition(follow, RunStatus.DONE, actor="worker")
        again = service.create_follow_up(wi, request_text="again", actor="me").id
    assert _client(session_factory).next_run(rid, wait_s=0) == again  # now the idle worker wins
    with session_scope(session_factory) as s:
        assert claim_next_run(s) is None
