"""Stored run logs and the run events stream (M7 design decision 1)."""

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import RunStatus, Stage
from sdlc_control_plane.api.routes.events import run_event_stream
from sdlc_control_plane.api.worker_api import WorkerApi
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.launcher.helpers import claimed_run


def _log(factory: sessionmaker[Session], rid: int, *texts: str) -> None:
    client = WorkerApi(factory, artifact_dir=Path("/nonexistent"))
    for text in texts:
        client.log(rid, Stage.PLAN, "info", text)


def _messages(chunks: list[str]) -> list[dict[str, str]]:
    out = []
    for chunk in chunks:
        if chunk.startswith(":") or chunk.startswith("retry:"):
            continue
        fields = dict(line.split(": ", 1) for line in chunk.strip().splitlines())
        out.append(fields)
    return out


def test_logs_endpoint_after_and_limit(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    _log(session_factory, rid, "one", "two", "three")
    all_lines = client.get(f"/api/runs/{rid}/logs").json()
    assert [line["text"] for line in all_lines] == ["one", "two", "three"]
    first = all_lines[0]["id"]
    assert [line["text"] for line in client.get(f"/api/runs/{rid}/logs", params={"after": first}).json()] == [
        "two",
        "three",
    ]
    assert len(client.get(f"/api/runs/{rid}/logs", params={"limit": 1}).json()) == 1
    assert all_lines[0]["stage"] == "plan" and all_lines[0]["level"] == "info"
    assert client.get("/api/runs/999/logs").status_code == 404
    assert client.get("/api/runs/999/events").status_code == 404


def test_events_stream_logs_and_run_state(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    _log(session_factory, rid, "one", "two")

    def later() -> None:
        time.sleep(0.2)
        _log(session_factory, rid, "three")
        with session_scope(session_factory) as s:
            RunService(s).transition(rid, RunStatus.DONE, actor="worker")

    threading.Thread(target=later).start()
    messages = _messages(list(run_event_stream(session_factory, rid, after=0, poll_s=0.05)))
    logs = [m for m in messages if m["event"] == "log"]
    assert [json.loads(m["data"])["text"] for m in logs] == ["one", "two", "three"]
    assert [int(m["id"]) for m in logs] == sorted(int(m["id"]) for m in logs)
    runs = [json.loads(m["data"]) for m in messages if m["event"] == "run"]
    assert runs[0]["status"] == "RUNNING" and runs[-1]["status"] == "DONE"
    assert set(runs[-1]) == {"status", "current_stage", "pending_approval_id", "pr_url"}


def test_events_resume_after_last_event_id(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    _log(session_factory, rid, "one", "two", "three")
    with session_scope(session_factory) as s:
        RunService(s).transition(rid, RunStatus.FAILED, actor="worker")
    ids = [line["id"] for line in client.get(f"/api/runs/{rid}/logs").json()]
    with client.stream("GET", f"/api/runs/{rid}/events", headers={"Last-Event-ID": str(ids[1])}) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        body = response.read().decode()
    logs = [m for m in _messages(body.split("\n\n")) if m.get("event") == "log"]
    assert [int(m["id"]) for m in logs] == [ids[2]]
    with client.stream("GET", f"/api/runs/{rid}/events", headers={"Last-Event-ID": "junk"}) as response:
        assert len([m for m in _messages(response.read().decode().split("\n\n")) if m.get("event") == "log"]) == 3


@pytest.mark.parametrize("target", [RunStatus.CANCELLED, RunStatus.FAILED])
def test_events_end_on_terminal(session_factory: sessionmaker[Session], target: RunStatus) -> None:
    rid = claimed_run(session_factory)
    with session_scope(session_factory) as s:
        RunService(s).transition(rid, target, actor="me")
    messages = _messages(list(run_event_stream(session_factory, rid, after=0, poll_s=0.01)))
    assert [m["event"] for m in messages] == ["run"]
    assert json.loads(messages[0]["data"])["status"] == target.value


def test_events_end_when_parked(session_factory: sessionmaker[Session]) -> None:
    from datetime import timedelta

    from sdlc_contract.clock import utcnow
    from sdlc_contract.human import Decision, HumanRequest, RequestKind
    from sdlc_control_plane.core.approvals import ApprovalService

    rid = claimed_run(session_factory)
    with session_scope(session_factory) as s:
        request = HumanRequest(RequestKind.PLAN, Stage.PLAN, "plan", (Decision.APPROVE,))
        ApprovalService(s).create(rid, request, expires_in=timedelta(seconds=1))
        ApprovalService(s).expire_due(utcnow() + timedelta(hours=1))
    messages = _messages(list(run_event_stream(session_factory, rid, after=0, poll_s=0.01)))
    assert json.loads(messages[-1]["data"])["status"] == "PARKED"


def test_events_keepalive(session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)

    def finish() -> None:
        time.sleep(0.3)
        with session_scope(session_factory) as s:
            RunService(s).transition(rid, RunStatus.DONE, actor="worker")

    threading.Thread(target=finish).start()
    chunks = list(run_event_stream(session_factory, rid, after=0, poll_s=0.02, keepalive_s=0.1))
    assert any(c.startswith(": keep-alive") for c in chunks)


def test_events_stream_ends_after_max_duration(session_factory: sessionmaker[Session]) -> None:
    """A stream never stays open for long (uvicorn waits for open connections before shutting down); the browser
    reconnects with Last-Event-ID, sooner than its 3 s default thanks to `retry:`."""
    rid = claimed_run(session_factory)  # RUNNING: never ends by itself
    started = time.monotonic()
    chunks = list(run_event_stream(session_factory, rid, after=0, poll_s=0.02, max_s=0.2))
    assert time.monotonic() - started < 2
    assert chunks[0] == "retry: 1000\n\n"


def test_events_huge_last_event_id(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    _log(session_factory, rid, "one")
    with session_scope(session_factory) as s:
        RunService(s).transition(rid, RunStatus.DONE, actor="worker")
    with client.stream("GET", f"/api/runs/{rid}/events", headers={"Last-Event-ID": "9" * 30}) as response:
        body = response.read().decode()
    assert "event: run" in body  # no OverflowError: an id past any log line means "nothing new"
