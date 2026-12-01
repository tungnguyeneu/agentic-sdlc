"""The control plane serves the built UI with an SPA fallback (M7 design decision 4)."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.api.web import mount_web
from sdlc_control_plane.core.settings import Settings


def _app(sqlite_url: str, factory: sessionmaker[Session], web_dir: Path | None) -> FastAPI:
    settings = Settings(_env_file=None, database_url=sqlite_url, dispatcher_enabled=False, web_dir=web_dir)
    return create_app(settings, factory)


def test_spa_served_with_fallback(sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>app</html>")
    (web / "main.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("nope")
    with TestClient(_app(sqlite_url, session_factory, web)) as client:
        assert client.get("/").text == "<html>app</html>"
        assert client.get("/runs/3").text == "<html>app</html>"
        assert client.get("/approvals").text == "<html>app</html>"
        assert client.get("/main.js").text == "console.log(1)"
        assert client.get("/missing.js").status_code == 404
        api_404 = client.get("/api/nope")
        assert api_404.status_code == 404 and api_404.headers["content-type"].startswith("application/json")
        assert client.get("/api/runs").status_code == 200
        assert client.get("/healthz").json() == {"status": "ok"}
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
            assert "nope" not in client.get(path).text, path


def test_no_build_no_ui(sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    assert mount_web(FastAPI(), tmp_path / "missing") is False
    assert mount_web(FastAPI(), None) is False
    with TestClient(_app(sqlite_url, session_factory, tmp_path / "missing")) as client:
        assert client.get("/").status_code == 404
        assert client.get("/api/runs").status_code == 200
