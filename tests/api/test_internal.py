"""The internal worker API (architecture §9; M8 design decision 1)."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.runs import RunService
from app.db.models import LogLine
from app.db.session import session_scope
from tests.launcher.helpers import claimed_run, queue_run


def _token(factory: sessionmaker[Session], rid: int) -> str:
    with session_scope(factory) as s:
        return RunService(s).issue_worker_token(rid)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_internal_auth(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    other = queue_run(session_factory, "file:///other.git")
    token = _token(session_factory, rid)
    other_token = _token(session_factory, other)
    assert client.get(f"/internal/runs/{rid}/job").status_code == 401
    assert client.get(f"/internal/runs/{rid}/job", headers=_auth("nope")).status_code == 401
    assert client.get(f"/internal/runs/{rid}/job", headers=_auth(other_token)).status_code == 401
    assert client.get(f"/internal/runs/{rid}/job", headers=_auth(token)).status_code == 200
    assert client.post(f"/internal/runs/{rid}/finish", json={"status": "DONE"}, headers=_auth(token)).status_code == 200
    assert client.get(f"/internal/runs/{rid}/job", headers=_auth(token)).status_code == 409
    no_token = queue_run(session_factory, "file:///third.git")
    assert client.get(f"/internal/runs/{no_token}/job", headers=_auth(token)).status_code == 401


def test_internal_routes_drive_a_run(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    base = f"/internal/runs/{rid}"
    job = client.get(f"{base}/job", headers=h).json()
    assert (job["run_id"], job["entry_stage"], job["autonomy"]) == (rid, "plan", "supervised")
    assert client.post(f"{base}/stages/plan/start", headers=h).status_code == 200
    report = {"stage": "plan", "passed": True, "summary": "ok", "checkpoint_sha": "a" * 40}
    assert client.post(f"{base}/stages/plan/finish", json=report, headers=h).status_code == 200
    lines = [{"stage": "plan", "level": "info", "text": "one"}, {"stage": None, "level": "warning", "text": "two"}]
    assert client.post(f"{base}/logs", json=lines, headers=h).status_code == 200
    with session_scope(session_factory) as s:
        assert [r.text for r in s.scalars(select(LogLine).where(LogLine.run_id == rid))] == ["one", "two"]
    put = lambda: client.put(f"{base}/artifacts/plan.json", content=b'{"x": 1}', headers=h).json()  # noqa: E731
    assert (put()["version"], put()["version"]) == (1, 2)
    assert client.post(f"{base}/heartbeat", headers=h).status_code == 200
    request = {"kind": "plan", "stage": "plan", "summary": "plan", "options": ["approve", "reject"]}
    req_id = client.post(f"{base}/human-requests", json=request, headers=h).json()["id"]
    assert client.get(f"/api/runs/{rid}").json()["status"] == "AWAITING_APPROVAL"
    pending = client.get(f"{base}/human-requests/{req_id}", params={"wait": 0}, headers=h).json()
    assert pending == {"status": "pending", "decision": None}
    assert client.post(f"/api/approvals/{req_id}/decision", json={"decision": "approve"}).status_code == 200
    reply = client.get(f"{base}/human-requests/{req_id}", params={"wait": 1}, headers=h).json()
    assert (reply["status"], reply["decision"]["decision"]) == ("decided", "approve")
    assert client.post(f"{base}/pr", json={"title": "t", "body": "b"}, headers=h).json() == {"url": None}
    assert client.post(f"{base}/finish", json={"status": "DONE", "error": None}, headers=h).status_code == 200
    assert client.get(f"/api/runs/{rid}").json()["status"] == "DONE"


def test_internal_errors(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    base = f"/internal/runs/{rid}"
    report = {"stage": "build", "passed": True}
    assert client.post(f"{base}/stages/build/finish", json=report, headers=h).status_code == 409
    assert client.post(f"{base}/stages/plan/finish", json=report, headers=h).status_code == 422  # stage mismatch
    big = b"x" * (16 * 1024 * 1024 + 1)
    assert client.put(f"{base}/artifacts/big.txt", content=big, headers=h).status_code == 413
    assert client.put(f"{base}/artifacts/.hidden", content=b"x", headers=h).status_code == 422
    assert client.put(f"{base}/artifacts/..%2fx", content=b"x", headers=h).status_code != 200
    lines = [{"stage": None, "level": "info", "text": "x"}] * 501
    assert client.post(f"{base}/logs", json=lines, headers=h).status_code == 422
    assert client.post(f"{base}/finish", json={"status": "RUNNING"}, headers=h).status_code == 409


def test_internal_mailbox_pause_and_next(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    from app.core.mailbox_service import MailboxService
    from sdlc_contract.mailbox import MessageType

    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    base = f"/internal/runs/{rid}"
    with session_scope(session_factory) as s:
        wi = RunService(s).get_run(rid).job.work_item_id
        mid = MailboxService(s).post(wi, MessageType.INFO, "use UTC", actor="me").id
    got = client.get(f"{base}/messages", params={"types": "pause,resume"}, headers=h).json()
    assert got == []
    got = client.get(f"{base}/messages", params={"types": "info", "wait": 0}, headers=h).json()
    assert got == [{"id": mid, "type": "info", "body": "use UTC", "sender": "me"}]
    assert client.get(f"{base}/messages", params={"types": "shout"}, headers=h).status_code == 422
    assert client.get(f"{base}/messages", params={"types": "info", "wait": 31}, headers=h).status_code == 422
    settle = {"applied": True, "note": "shown"}
    assert client.post(f"{base}/messages/{mid}", json=settle, headers=h).status_code == 200
    assert client.post(f"{base}/messages/{mid}", json=settle, headers=h).status_code == 409
    assert client.post(f"{base}/messages/9999", json=settle, headers=h).status_code == 404
    assert client.post(f"{base}/pause", json={"paused": True}, headers=h).status_code == 200
    assert client.get(f"/api/runs/{rid}").json()["status"] == "PAUSED"
    assert client.post(f"{base}/pause", json={"paused": False}, headers=h).status_code == 200
    assert client.post(f"{base}/finish", json={"status": "DONE"}, headers=h).status_code == 200
    # Idle reuse is off by default: an ended run's token is dead, also for /next.
    assert client.post(f"{base}/next", json={"wait": 0}, headers=h).status_code == 409


def _idle_client(sqlite_url: str, factory: sessionmaker[Session], idle_s: float) -> TestClient:
    from app.api.main import create_app
    from app.core.settings import Settings

    settings = Settings(_env_file=None, database_url=sqlite_url, dispatcher_enabled=False, worker_idle_s=idle_s)
    return TestClient(create_app(settings, factory))


def test_internal_next_with_idle_reuse(sqlite_url: str, session_factory: sessionmaker[Session]) -> None:
    from datetime import timedelta

    from sdlc_contract.clock import utcnow

    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    base = f"/internal/runs/{rid}"
    with _idle_client(sqlite_url, session_factory, 60) as client:
        assert client.post(f"{base}/finish", json={"status": "DONE"}, headers=h).status_code == 200
        assert client.post(f"{base}/next", json={"wait": 0}, headers=h).json() == {"run_id": None}
        with session_scope(session_factory) as s:
            wi = RunService(s).get_run(rid).job.work_item_id
            follow = RunService(s).create_follow_up(wi, request_text="more", actor="me").id
        assert client.post(f"{base}/next", json={"wait": 0}, headers=h).json() == {"run_id": follow}
        assert client.get(f"/api/runs/{follow}").json()["status"] == "RUNNING"
        assert client.get(f"/internal/runs/{follow}/job", headers=h).status_code == 200  # same token, new run
        # The reply was lost and the worker asks again: the run its token now holds, until that run starts.
        assert client.post(f"{base}/next", json={"wait": 0}, headers=h).json() == {"run_id": follow}
        assert client.post(f"/internal/runs/{follow}/stages/plan/start", headers=h).status_code == 200
        assert client.post(f"{base}/next", json={"wait": 0}, headers=h).status_code == 401  # the token moved
        # Past the idle window the ended run's token is dead.
        assert client.post(f"/internal/runs/{follow}/finish", json={"status": "DONE"}, headers=h).status_code == 200
        with session_scope(session_factory) as s:
            RunService(s).get_run(follow).ended_at = utcnow() - timedelta(seconds=61)
        assert client.post(f"/internal/runs/{follow}/next", json={"wait": 0}, headers=h).status_code == 409


def test_internal_next_refuses_failed_run(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    assert client.post(f"/internal/runs/{rid}/finish", json={"status": "FAILED"}, headers=h).status_code == 200
    assert client.post(f"/internal/runs/{rid}/next", json={"wait": 0}, headers=h).status_code == 409
