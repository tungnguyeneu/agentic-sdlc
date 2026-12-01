"""The internal worker API (architecture §9; M8 design decision 1)."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.models import LogLine
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.launcher.helpers import claimed_run, queue_run


def _token(factory: sessionmaker[Session], rid: int) -> str:
    with session_scope(factory) as s:
        return RunService(s).issue_worker_token(rid)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-SDLC-Contract": "1"}


def test_internal_auth(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    other = queue_run(session_factory, "file:///other.git")
    token = _token(session_factory, rid)
    other_token = _token(session_factory, other)
    assert client.get(f"/internal/v1/runs/{rid}/job", headers={"X-SDLC-Contract": "1"}).status_code == 401
    assert client.get(f"/internal/v1/runs/{rid}/job", headers=_auth("nope")).status_code == 401
    assert client.get(f"/internal/v1/runs/{rid}/job", headers=_auth(other_token)).status_code == 401
    assert client.get(f"/internal/v1/runs/{rid}/job", headers=_auth(token)).status_code == 200
    assert (
        client.post(f"/internal/v1/runs/{rid}/finish", json={"status": "DONE"}, headers=_auth(token)).status_code == 200
    )
    assert client.get(f"/internal/v1/runs/{rid}/job", headers=_auth(token)).status_code == 409
    no_token = queue_run(session_factory, "file:///third.git")
    assert client.get(f"/internal/v1/runs/{no_token}/job", headers=_auth(token)).status_code == 401


def test_internal_routes_drive_a_run(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    base = f"/internal/v1/runs/{rid}"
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
    base = f"/internal/v1/runs/{rid}"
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


def test_internal_mailbox_and_pause(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    from sdlc_contract.mailbox import MessageType
    from sdlc_control_plane.core.mailbox_service import MailboxService

    rid = claimed_run(session_factory)
    h = _auth(_token(session_factory, rid))
    base = f"/internal/v1/runs/{rid}"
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
    assert client.post(f"{base}/next", json={"wait": 0}, headers=h).status_code in (404, 405)  # idle reuse is gone


def test_contract_version_checked(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid = claimed_run(session_factory)
    token = {"Authorization": f"Bearer {_token(session_factory, rid)}"}
    missing = client.get(f"/internal/v1/runs/{rid}/job", headers=token)
    assert missing.status_code == 426 and "speaks 1" in missing.json()["detail"]
    other = client.get(f"/internal/v1/runs/{rid}/job", headers={**token, "X-SDLC-Contract": "2"})
    assert other.status_code == 426
    assert other.json()["detail"] == "worker speaks contract 2; this control plane speaks 1"
    assert client.get(f"/internal/v1/runs/{rid}/job", headers={**token, "X-SDLC-Contract": "1"}).status_code == 200
    old_prefix = "/internal/" + f"runs/{rid}/job"  # before the contract was versioned
    assert client.get(old_prefix, headers=token).status_code in (404, 405)
