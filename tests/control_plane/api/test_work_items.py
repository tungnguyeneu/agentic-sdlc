from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import RunStatus
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.api.conftest import make_repo


def _run(client: TestClient) -> dict:  # type: ignore[type-arg]
    r = client.post("/api/runs", json={"repository_id": make_repo(client), "request_text": "add x"})
    assert r.status_code == 201, r.text
    body: dict = r.json()  # type: ignore[type-arg]
    return body


def _finish(factory: sessionmaker[Session], run_id: int, pr_url: str | None = None) -> None:
    with session_scope(factory) as s:
        service = RunService(s)
        service.transition(run_id, RunStatus.RUNNING, actor="system")
        service.transition(run_id, RunStatus.DONE, actor="worker")
        if pr_url:
            service.get_run(run_id).job.work_item.pr_url = pr_url


def test_run_out_has_job_kind(client: TestClient) -> None:
    run = _run(client)
    assert run["job_kind"] == "initial"


def test_work_item_view(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    run = _run(client)
    _finish(session_factory, run["id"], "http://git/pr/1")
    follow = client.post(f"/api/work-items/{run['work_item_id']}/jobs", json={"request_text": "more"}).json()
    r = client.get(f"/api/work-items/{run['work_item_id']}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == run["work_item_id"]
    assert body["pr_url"] == "http://git/pr/1"
    assert body["branch"] == f"agent/wi-{run['work_item_id']}"
    assert body["base_branch"] == "main"
    jobs = body["jobs"]
    assert [(j["kind"], j["run_ids"]) for j in jobs] == [("initial", [run["id"]]), ("follow_up", [follow["id"]])]
    assert jobs[1]["status"] == "QUEUED" and jobs[1]["request_text"] == "more" and jobs[1]["entry_stage"] == "plan"
    assert client.get("/api/work-items/999").status_code == 404


def test_follow_up_endpoint(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    run = _run(client)
    wi = run["work_item_id"]
    assert client.post(f"/api/work-items/{wi}/jobs", json={"request_text": "x"}).status_code == 409  # initial queued
    _finish(session_factory, run["id"])
    r = client.post(f"/api/work-items/{wi}/jobs", json={"request_text": "more", "entry_stage": "implement"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["status"], out["job_kind"], out["work_item_id"]) == ("QUEUED", "follow_up", wi)
    assert out["request_text"] == "more"
    assert client.post(f"/api/work-items/{wi}/jobs", json={"request_text": "again"}).status_code == 409
    r = client.post(f"/api/work-items/{wi}/jobs", json={"request_text": "x", "entry_stage": "sonar"})
    assert r.status_code == 422
    assert client.post(f"/api/work-items/{wi}/jobs", json={"request_text": ""}).status_code == 422
    assert client.post("/api/work-items/999/jobs", json={"request_text": "x"}).status_code == 404


def test_messages_endpoint(client: TestClient) -> None:
    wi = _run(client)["work_item_id"]
    r = client.post(f"/api/work-items/{wi}/messages", json={"type": "info", "body": "use UTC"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["type"], out["body"], out["status"], out["sender"]) == ("info", "use UTC", "pending", "me")
    assert out["note"] is None and out["run_id"] is None
    assert client.post(f"/api/work-items/{wi}/messages", json={"type": "instruction"}).status_code == 422
    assert client.post(f"/api/work-items/{wi}/messages", json={"type": "instruction", "body": " "}).status_code == 422
    assert client.post(f"/api/work-items/{wi}/messages", json={"type": "shout", "body": "x"}).status_code == 422
    assert client.post(f"/api/work-items/{wi}/messages", json={"type": "pause"}).status_code == 201
    listed = client.get(f"/api/work-items/{wi}/messages").json()
    assert [(m["type"], m["status"]) for m in listed] == [("info", "pending"), ("pause", "pending")]
    assert client.post("/api/work-items/999/messages", json={"type": "pause"}).status_code == 404
    assert client.get("/api/work-items/999/messages").status_code == 404


def test_message_body_capped(client: TestClient) -> None:
    wi = _run(client)["work_item_id"]
    r = client.post(f"/api/work-items/{wi}/messages", json={"type": "info", "body": "x" * 20_001})
    assert r.status_code == 422
    r = client.post(f"/api/work-items/{wi}/messages", json={"type": "info", "body": "x" * 20_000})
    assert r.status_code == 201


def test_control_message_without_a_run_is_409(client: TestClient, session_factory: sessionmaker[Session]) -> None:
    run = _run(client)
    _finish(session_factory, run["id"])
    r = client.post(f"/api/work-items/{run['work_item_id']}/messages", json={"type": "cancel"})
    assert r.status_code == 409 and "no run" in r.json()["detail"]


def test_follow_up_with_disabled_launcher_refused(sqlite_url: str, session_factory: sessionmaker[Session]) -> None:
    from sdlc_control_plane.api.main import create_app
    from sdlc_control_plane.core.settings import Settings
    from sdlc_control_plane.db.models import Job

    settings = Settings(
        _env_file=None, database_url=sqlite_url, dispatcher_enabled=False, launcher="docker", launchers="docker"
    )
    with TestClient(create_app(settings, session_factory)) as client:
        run = _run(client)
        _finish(session_factory, run["id"])
        wi = run["work_item_id"]
        r = client.post(f"/api/work-items/{wi}/jobs", json={"request_text": "more", "launcher": "local"})
        assert r.status_code == 422
        with session_scope(session_factory) as s:
            assert s.query(Job).count() == 1
        ok = client.post(f"/api/work-items/{wi}/jobs", json={"request_text": "more"})
        assert ok.status_code == 201 and ok.json()["launcher"] == "docker"
