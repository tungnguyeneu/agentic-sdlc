import pytest
from fastapi.testclient import TestClient

from sdlc_control_plane.api.main import create_app


def test_healthz_ok() -> None:
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_healthz_does_not_need_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDLC_DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/none")
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 200


def test_lifespan_with_database_down_still_serves_healthz() -> None:
    from sdlc_control_plane.core.settings import Settings

    settings = Settings(
        _env_file=None, database_url="postgresql+psycopg://x:y@127.0.0.1:1/none", dispatch_interval_s=0.05
    )
    with TestClient(create_app(settings)) as c:
        assert c.get("/healthz").status_code == 200
