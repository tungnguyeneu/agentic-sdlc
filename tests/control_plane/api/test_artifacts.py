"""Run artifacts: list and download as plain text, only from inside the artifact directory."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import RunStatus
from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.api.worker_api import WorkerApi
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.models import Artifact
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.api.conftest import make_repo


@pytest.fixture
def work_client(sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None, database_url=sqlite_url, dispatcher_enabled=False, local_user="me", work_dir=tmp_path / "work"
    )
    with TestClient(create_app(settings, session_factory)) as c:
        yield c


def _run(client: TestClient, factory: sessionmaker[Session]) -> int:
    repo_id = make_repo(client)
    rid: int = client.post("/api/runs", json={"repository_id": repo_id, "request_text": "x"}).json()["id"]
    with session_scope(factory) as s:
        RunService(s).transition(rid, RunStatus.RUNNING, actor="system")
    return rid


def test_artifact_latest_and_version(
    work_client: TestClient, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    rid = _run(work_client, session_factory)
    store = WorkerApi(session_factory, artifact_dir=tmp_path / "work" / "artifacts")
    store.put_artifact(rid, "plan.json", b'{"v": 1}')
    store.put_artifact(rid, "plan.json", b'{"v": 2}')
    listed = work_client.get(f"/api/runs/{rid}/artifacts").json()
    assert [(a["name"], a["version"]) for a in listed] == [("plan.json", 1), ("plan.json", 2)]
    latest = work_client.get(f"/api/runs/{rid}/artifacts/plan.json")
    assert latest.status_code == 200
    assert latest.content == b'{"v": 2}'
    assert latest.headers["content-type"] == "text/plain; charset=utf-8"
    assert latest.headers["x-content-type-options"] == "nosniff"
    assert work_client.get(f"/api/runs/{rid}/artifacts/plan.json", params={"version": 1}).content == b'{"v": 1}'
    assert work_client.get(f"/api/runs/{rid}/artifacts/plan.json", params={"version": 3}).status_code == 404
    assert work_client.get(f"/api/runs/{rid}/artifacts/nope.md").status_code == 404
    assert work_client.get("/api/runs/999/artifacts").status_code == 404


def test_artifact_storage_outside_dir_refused(
    work_client: TestClient, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    rid = _run(work_client, session_factory)
    outside = tmp_path / "secret.txt"
    outside.write_text("do not serve")
    (tmp_path / "work" / "artifacts").mkdir(parents=True)
    link = tmp_path / "work" / "artifacts" / "link.md"
    link.symlink_to(outside)
    with session_scope(session_factory) as s:
        s.add(Artifact(run_id=rid, name="leak.md", version=1, storage_ref=str(outside), sha256="0" * 64))
        s.add(Artifact(run_id=rid, name="link.md", version=1, storage_ref=str(link), sha256="0" * 64))
    assert work_client.get(f"/api/runs/{rid}/artifacts/leak.md").status_code == 404
    assert work_client.get(f"/api/runs/{rid}/artifacts/link.md").status_code == 404
