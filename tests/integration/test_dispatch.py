import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.models import AuditEvent
from sdlc_control_plane.db.session import make_engine, make_session_factory, session_scope
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.wiring import build_worker
from tests.control_plane.launcher.helpers import remote_url
from tests.integration.harness import app_with_threads
from tests.worker_core.workspace.gitrepo import run_git

TERMINAL = ("DONE", "FAILED", "CANCELLED", "INTERRUPTED", "PARKED", "ESCALATED")


def _app(settings: Settings) -> TestClient:
    """The control plane with the dispatcher on; runs go to the real worker in threads, over HTTP."""
    factory = make_session_factory(make_engine(settings.database_url))
    worker = build_worker(WorkerSettings(work_dir=settings.work_dir))
    client, _ = app_with_threads(settings, factory, worker)
    return client


def _wait(
    client: TestClient, run_id: int, done: Callable[[dict[str, Any]], bool], timeout_s: float = 20
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    body: dict[str, Any] = client.get(f"/api/runs/{run_id}").json()
    while not done(body) and time.monotonic() < deadline:
        time.sleep(0.05)
        body = client.get(f"/api/runs/{run_id}").json()
    if not done(body):
        logs = client.get(f"/api/runs/{run_id}/logs", params={"limit": 1000}).json()
        stages = [(s["stage"], s["attempt"], s["status"]) for s in body["stages"]]
        tail = [f"{line['stage']} {line['level']} {line['text'][:200]}" for line in logs[-25:]]
        raise AssertionError(f"run {run_id} {body['status']} at {body['current_stage']}; {stages}; logs: {tail}")
    return body


def _next_approval(client: TestClient, run_id: int, seen: set[int]) -> dict[str, Any]:
    body = _wait(client, run_id, lambda b: b["pending_approval_id"] not in (None, *seen) or b["status"] in TERMINAL)
    assert body["status"] == "AWAITING_APPROVAL", body
    seen.add(body["pending_approval_id"])
    approval: dict[str, Any] = client.get(f"/api/approvals/{body['pending_approval_id']}").json()
    return approval


def _decide(client: TestClient, approval: dict[str, Any], **decision: Any) -> None:
    r = client.post(f"/api/approvals/{approval['id']}/decision", json=decision)
    assert r.status_code == 200, r.text


def _run_to_done(url: str, tmp: Path) -> None:
    """Supervised: the run waits at the plan, takes a change request, then the tests and pre-PR approvals, pushes the
    branch and ends DONE (no Git API token: no PR is opened)."""
    settings = Settings(_env_file=None, database_url=url, dispatch_interval_s=0.05, work_dir=tmp / "work")
    remote = remote_url(tmp)
    with _app(settings) as client:
        repo = client.post("/api/repositories", json={"name": "sample", "url": remote}).json()
        run = client.post("/api/runs", json={"repository_id": repo["id"], "request_text": "add x"}).json()
        seen: set[int] = set()
        plan = _next_approval(client, run["id"], seen)
        assert plan["kind"] == "plan" and plan["allowed_reentry"] == {"request_changes": ["plan"]}
        _decide(client, plan, decision="request_changes", reentry_stage="plan", comment="again")
        kinds = []
        for _ in range(3):
            approval = _next_approval(client, run["id"], seen)
            kinds.append(approval["kind"])
            _decide(client, approval, decision="approve")
        assert kinds == ["plan", "tests", "pre_pr"]
        body = _wait(client, run["id"], lambda b: b["status"] in TERMINAL)
        artifacts = {a["name"] for a in client.get(f"/api/runs/{run['id']}/artifacts").json()}
    assert body["status"] == "DONE", body
    assert [s["stage"] for s in body["stages"]].count("plan") == 2
    assert {s["status"] for s in body["stages"]} == {"passed"}
    assert all(re.fullmatch(r"[0-9a-f]{40}", s["checkpoint_sha"] or "") for s in body["stages"])
    assert body["stages"][-1]["summary"].startswith("pr: pushed")
    assert {"change-request-1.md", "tests.diff", "diff.patch", "pr.md"} <= artifacts
    pushed = run_git(["--git-dir", remote.removeprefix("file://"), "rev-parse", "agent/wi-1"], tmp)
    assert pushed == body["stages"][-1]["checkpoint_sha"]

    engine = make_engine(url)
    try:
        with session_scope(make_session_factory(engine)) as s:
            actions = [e.action for e in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]
            assert actions.count("approval.requested") == 4 and actions.count("approval.decided") == 4
    finally:
        engine.dispose()


def test_pending_run_parks_after_expiry(sqlite_url: str, tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=sqlite_url,
        dispatch_interval_s=0.05,
        work_dir=tmp_path / "work",
        approval_expiry_h=0.0001,  # 0.36 s
    )
    with _app(settings) as client:
        repo = client.post("/api/repositories", json={"name": "sample", "url": remote_url(tmp_path)}).json()
        run = client.post("/api/runs", json={"repository_id": repo["id"], "request_text": "add x"}).json()
        body = _wait(client, run["id"], lambda b: b["status"] == "PARKED")
        approvals = client.get("/api/approvals", params={"run_id": run["id"]}).json()
    assert body["error"] == f"approval {approvals[0]['id']} expired"
    assert approvals[0]["status"] == "expired"


def test_run_goes_to_done_through_dispatcher(sqlite_url: str, tmp_path: Path) -> None:
    _run_to_done(sqlite_url, tmp_path)


@pytest.mark.postgres
def test_run_goes_to_done_postgres(pg_url: str, tmp_path: Path) -> None:
    _run_to_done(pg_url, tmp_path)


def test_shutdown_releases_waiting_worker(sqlite_url: str, tmp_path: Path) -> None:
    """Stopping the control plane ends a worker that waits for a human (review finding: the process hung at exit).
    The run stays waiting; the next startup marks it INTERRUPTED."""
    import threading

    settings = Settings(_env_file=None, database_url=sqlite_url, dispatch_interval_s=0.05, work_dir=tmp_path / "work")
    with _app(settings) as client:
        repo = client.post("/api/repositories", json={"name": "sample", "url": remote_url(tmp_path)}).json()
        run = client.post("/api/runs", json={"repository_id": repo["id"], "request_text": "add x"}).json()
        _wait(client, run["id"], lambda b: b["status"] == "AWAITING_APPROVAL")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(t.name.startswith("test-worker") for t in threading.enumerate()):
        time.sleep(0.05)
    assert not [t.name for t in threading.enumerate() if t.name.startswith("test-worker")]
