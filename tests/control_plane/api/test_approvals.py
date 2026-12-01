"""Approvals inbox and decision endpoint (architecture §6, M6 design decision 14)."""

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.human import Decision, HumanRequest, RequestKind
from sdlc_contract.states import RunStatus, Stage
from sdlc_control_plane.core.approvals import ApprovalService
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.api.conftest import make_repo

D = Decision


def _waiting_run(client: TestClient, factory: sessionmaker[Session], url: str = "file:///r.git") -> tuple[int, int]:
    repo_id = make_repo(client, url)
    rid = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "x"}).json()["id"]
    with session_scope(factory) as s:
        RunService(s).transition(rid, RunStatus.RUNNING, actor="system")
        request = HumanRequest(
            RequestKind.PRE_PR,
            Stage.PR,
            "ready for PR",
            (D.APPROVE, D.REQUEST_CHANGES, D.ABORT),
            artifacts=(("diff.patch", 1),),
            suggested_reentry=Stage.IMPLEMENT,
        )
        req_id = ApprovalService(s).create(rid, request, expires_in=timedelta(hours=1)).id
    return rid, req_id


def test_inbox_lists_pending(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _waiting_run(client, session_factory)
    other_rid, other_req = _waiting_run(client, session_factory, "file:///other.git")
    client.post(f"/api/approvals/{other_req}/decision", json={"decision": "approve"})
    inbox = client.get("/api/approvals", params={"status": "pending"}).json()
    assert [a["id"] for a in inbox] == [req_id]
    item = inbox[0]
    assert (item["run_id"], item["kind"], item["stage"], item["status"]) == (rid, "pre_pr", "pr", "pending")
    assert item["options"] == ["approve", "request_changes", "abort"]
    assert item["artifacts"] == [{"name": "diff.patch", "version": 1}]
    assert item["allowed_reentry"] == {"request_changes": ["plan", "tests", "implement"]}
    assert item["suggested_reentry"] == "implement"
    assert [a["id"] for a in client.get("/api/approvals", params={"run_id": other_rid}).json()] == [other_req]
    assert client.get(f"/api/approvals/{req_id}").json()["summary"] == "ready for PR"
    assert client.get("/api/approvals/999").status_code == 404


def test_decision_endpoint_statuses(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _waiting_run(client, session_factory)
    r = client.post(f"/api/approvals/{req_id}/decision", json={"decision": "edit", "plan": {"title": "x"}})
    assert r.status_code == 422
    assert "edit is not offered" in r.text
    assert client.get(f"/api/approvals/{req_id}").json()["status"] == "pending"
    assert client.get(f"/api/runs/{rid}").json()["status"] == "AWAITING_APPROVAL"
    bad_reentry = {"decision": "request_changes", "reentry_stage": "sonar"}
    assert client.post(f"/api/approvals/{req_id}/decision", json=bad_reentry).status_code == 422
    bad_comment = {"decision": "request_changes", "inline_comments": [{"text": "x", "criterion": "T-1"}]}
    assert client.post(f"/api/approvals/{req_id}/decision", json=bad_comment).status_code == 422
    r = client.post(f"/api/approvals/{req_id}/decision", json={"decision": "approve", "comment": "ship it"})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["decision"], r.json()["decided_by"]) == ("decided", "approve", "me")
    assert client.get(f"/api/runs/{rid}").json()["status"] == "RUNNING"
    assert client.post(f"/api/approvals/{req_id}/decision", json={"decision": "abort"}).status_code == 409
    assert client.post("/api/approvals/999/decision", json={"decision": "approve"}).status_code == 404


def test_run_out_has_pending_approval_and_pr_url(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    rid, req_id = _waiting_run(client, session_factory)
    body = client.get(f"/api/runs/{rid}").json()
    assert (body["pending_approval_id"], body["pr_url"]) == (req_id, None)
    client.post(f"/api/approvals/{req_id}/decision", json={"decision": "approve"})
    with session_scope(session_factory) as s:
        RunService(s).record_pr(rid, number=3, url="http://localhost:3000/sdlc/r/pulls/3", actor="worker")
    body = client.get(f"/api/runs/{rid}").json()
    assert (body["pending_approval_id"], body["pr_url"], body["status"]) == (
        None,
        "http://localhost:3000/sdlc/r/pulls/3",
        "PR_OPEN",
    )
