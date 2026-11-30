import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.main import create_app
from app.core.settings import Settings
from app.db.models import AuditEvent
from app.db.session import make_engine, make_session_factory, session_scope
from tests.launcher.helpers import remote_url


def _run_to_done(url: str, tmp: Path) -> None:
    settings = Settings(_env_file=None, database_url=url, dispatch_interval_s=0.05, work_dir=tmp / "work")
    with TestClient(create_app(settings)) as client:
        repo = client.post("/api/repositories", json={"name": "sample", "url": remote_url(tmp)}).json()
        run = client.post("/api/runs", json={"repository_id": repo["id"], "request_text": "add x"}).json()
        deadline = time.monotonic() + 10
        body = run
        while body["status"] != "DONE" and time.monotonic() < deadline:
            time.sleep(0.05)
            body = client.get(f"/api/runs/{run['id']}").json()
    assert body["status"] == "DONE", body
    assert len(body["stages"]) == 9
    assert {s["status"] for s in body["stages"]} == {"passed"}
    assert all(re.fullmatch(r"[0-9a-f]{40}", s["checkpoint_sha"] or "") for s in body["stages"])
    assert body["started_at"] is not None
    assert body["ended_at"] is not None

    engine = make_engine(url)
    try:
        with session_scope(make_session_factory(engine)) as s:
            events = list(
                s.scalars(select(AuditEvent).where(AuditEvent.target == f"run:{run['id']}").order_by(AuditEvent.id))
            )
            assert [e.action for e in events] == ["run.created", "run.transition", "run.transition"]
            assert [e.payload.get("to") for e in events[1:]] == ["RUNNING", "DONE"]
    finally:
        engine.dispose()


def test_run_goes_to_done_through_dispatcher(sqlite_url: str, tmp_path: Path) -> None:
    _run_to_done(sqlite_url, tmp_path)


@pytest.mark.postgres
def test_run_goes_to_done_postgres(pg_url: str, tmp_path: Path) -> None:
    _run_to_done(pg_url, tmp_path)
