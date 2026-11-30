from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.runs import RunService
from app.core.states import RunStatus
from app.db.session import session_scope
from tests.api.conftest import make_repo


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
