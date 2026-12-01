from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.core.settings import Settings


@pytest.fixture
def client(sqlite_url: str, session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, database_url=sqlite_url, dispatcher_enabled=False, local_user="me")
    with TestClient(create_app(settings, session_factory)) as c:
        yield c


def make_repo(client: TestClient, url: str = "file:///r.git") -> int:
    r = client.post("/api/repositories", json={"name": "sample", "url": url})
    assert r.status_code == 201, r.text
    repo_id: int = r.json()["id"]
    return repo_id
