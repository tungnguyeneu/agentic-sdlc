from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import RunStatus
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.api.conftest import make_repo


def _create(client: TestClient, repo_id: int, **extra: object) -> dict[str, object]:
    r = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "add x", **extra})
    assert r.status_code == 201, r.text
    body: dict[str, object] = r.json()
    return body


def test_create_run_queued(client: TestClient) -> None:
    repo_id = make_repo(client)
    body = _create(client, repo_id)
    assert body["status"] == "QUEUED"
    assert body["stages"] == []
    assert body["repository_id"] == repo_id
    fetched = client.get(f"/api/runs/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "QUEUED"


def test_create_run_unknown_repo_404(client: TestClient) -> None:
    r = client.post("/api/runs", json={"repository_id": 999, "request_text": "x"})
    assert r.status_code == 404


def test_create_run_rejects_option_like_branch(client: TestClient) -> None:
    repo_id = make_repo(client)
    for branch in ("-x", "a b", ""):
        r = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "x", "base_branch": branch})
        assert r.status_code == 422, branch
    assert client.post("/api/runs", json={"repository_id": repo_id, "request_text": ""}).status_code == 422


def test_get_run_404(client: TestClient) -> None:
    assert client.get("/api/runs/999").status_code == 404


def test_list_runs_filter_and_order(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    repo_id = make_repo(client)
    ids = [int(str(_create(client, repo_id)["id"])) for _ in range(3)]
    with session_scope(session_factory) as s:
        RunService(s).transition(ids[1], RunStatus.RUNNING, actor="system")
    queued = client.get("/api/runs", params={"status": "QUEUED"})
    assert queued.status_code == 200
    assert [r["id"] for r in queued.json()] == [ids[2], ids[0]]
    assert len(client.get("/api/runs").json()) == 3
    assert len(client.get("/api/runs", params={"limit": 1}).json()) == 1
    assert client.get("/api/runs", params={"status": "NOPE"}).status_code == 422
    assert client.get("/api/runs", params={"limit": 0}).status_code == 422
    assert client.get("/api/runs", params={"limit": 201}).status_code == 422


def test_commit_failure_is_not_reported_as_created(sqlite_url: str, session_factory: sessionmaker[Session]) -> None:
    from sqlalchemy import event

    from sdlc_control_plane.api.main import create_app
    from sdlc_control_plane.core.settings import Settings

    settings = Settings(_env_file=None, database_url=sqlite_url, dispatcher_enabled=False)
    with TestClient(create_app(settings, session_factory), raise_server_exceptions=False) as c:
        repo_id = make_repo(c)

        def fail(session: Session) -> None:
            raise RuntimeError("commit failed")

        event.listen(session_factory, "before_commit", fail)
        try:
            r = c.post("/api/runs", json={"repository_id": repo_id, "request_text": "x"})
        finally:
            event.remove(session_factory, "before_commit", fail)
        assert r.status_code == 500
        assert c.get("/api/runs").json() == []


def test_hostile_ids_and_nul_rejected(client: TestClient) -> None:
    big = 99999999999999999999
    assert client.get(f"/api/runs/{big}").status_code == 422
    assert client.get("/api/runs/0").status_code == 422
    assert client.post("/api/runs", json={"repository_id": big, "request_text": "x"}).status_code == 422
    repo_id = make_repo(client)
    assert client.post("/api/runs", json={"repository_id": repo_id, "request_text": "a\u0000b"}).status_code == 422
    assert client.post("/api/repositories", json={"name": "a\u0000", "url": "u2"}).status_code == 422
    assert client.post("/api/repositories", json={"name": "a", "url": "u\u0000"}).status_code == 422


def test_hostile_branch_422(client: TestClient) -> None:
    repo_id = make_repo(client)
    for branch in ("a..b", "a.lock", ".hidden"):
        r = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "x", "base_branch": branch})
        assert r.status_code == 422, branch


def test_run_detail_shows_stage_usage(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    from sdlc_contract.states import Stage

    run_id = int(str(_create(client, make_repo(client))["id"]))
    with session_scope(session_factory) as s:
        service = RunService(s)
        service.transition(run_id, RunStatus.RUNNING, actor="system")
        service.start_stage(run_id, Stage.PLAN)
        service.finish_stage(
            run_id,
            Stage.PLAN,
            passed=True,
            summary=None,
            checkpoint_sha=None,
            input_tokens=10,
            output_tokens=5,
            cost_usd=0.25,
        )
    stage = client.get(f"/api/runs/{run_id}").json()["stages"][0]
    assert (stage["input_tokens"], stage["output_tokens"], stage["cost_usd"]) == (10, 5, 0.25)


def test_cancel_run_states(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    from datetime import timedelta

    from sdlc_contract.human import Decision, HumanRequest, RequestKind, RequestStatus
    from sdlc_contract.states import Stage
    from sdlc_control_plane.core.approvals import ApprovalService

    repo_id = make_repo(client)
    queued = _create(client, repo_id)["id"]
    r = client.post(f"/api/runs/{queued}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    assert r.json()["error"] == "cancelled by me"
    running = _create(client, repo_id)["id"]
    waiting = _create(client, repo_id)["id"]
    with session_scope(session_factory) as s:
        svc = RunService(s)
        svc.transition(running, RunStatus.RUNNING, actor="system")
        svc.transition(waiting, RunStatus.RUNNING, actor="system")
        request = HumanRequest(RequestKind.PLAN, Stage.PLAN, "plan", (Decision.APPROVE,))
        req_id = ApprovalService(s).create(waiting, request, expires_in=timedelta(hours=1)).id
    assert client.post(f"/api/runs/{running}/cancel").status_code == 409
    assert client.post("/api/runs/999/cancel").status_code == 404
    assert client.post(f"/api/runs/{waiting}/cancel").json()["status"] == "CANCELLED"
    with session_scope(session_factory) as s:
        assert ApprovalService(s).reply(waiting, req_id).status is RequestStatus.CANCELLED


def test_run_out_has_request_and_branch(client: TestClient) -> None:
    body = _create(client, make_repo(client))
    assert (body["request_text"], body["run_branch"], body["repository_name"]) == (
        "add x",
        f"agent/wi-{body['work_item_id']}",
        "sample",
    )


def test_launcher_per_run(client: TestClient) -> None:
    repo_id = make_repo(client)
    assert _create(client, repo_id)["launcher"] == "local"  # the server default (SDLC_LAUNCHER)
    assert _create(client, repo_id, launcher="docker")["launcher"] == "docker"
    r = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "x", "launcher": "k8s"})
    assert r.status_code == 422


def test_disabled_launcher_refused(sqlite_url: str, session_factory: sessionmaker[Session]) -> None:
    from sdlc_control_plane.api.main import create_app
    from sdlc_control_plane.core.settings import Settings

    settings = Settings(
        _env_file=None, database_url=sqlite_url, dispatcher_enabled=False, launcher="docker", launchers="docker"
    )
    with TestClient(create_app(settings, session_factory)) as client:
        repo_id = make_repo(client)
        r = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "x", "launcher": "local"})
        assert r.status_code == 422 and "local" in r.text
