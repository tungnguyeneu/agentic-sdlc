import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app


def test_healthz_ok() -> None:
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_healthz_does_not_need_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDLC_DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/none")
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 200
