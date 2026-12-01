"""The worker's entry point in a container: settings from env, the HTTP client, one run (M8 design decision 4)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import sdlc_worker.cli as container
from sdlc_contract.states import RunStatus
from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.core.queue import claim_run
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from tests.control_plane.launcher.helpers import load, queue_run, remote_url


def _setup(
    sqlite_url: str, factory: sessionmaker[Session], tmp: Path, monkeypatch: pytest.MonkeyPatch, *, good: bool = True
) -> tuple[int, str]:
    rid = queue_run(factory, remote_url(tmp), autonomy="autonomous")
    with session_scope(factory) as s:
        claim_run(s, rid)
        token = RunService(s).issue_worker_token(rid)
    token_file = tmp / "run_token"
    token_file.write_text((token if good else "wrong-token-value") + "\n")
    api = TestClient(create_app(Settings(_env_file=None, database_url=sqlite_url, dispatcher_enabled=False), factory))
    monkeypatch.setattr(container, "make_http", lambda base_url: api)
    for name, value in {
        "SDLC_RUN_ID": str(rid),
        "SDLC_CONTROL_PLANE_URL": "http://testserver",
        "SDLC_RUN_TOKEN_FILE": str(token_file),
        "SDLC_WORK_DIR": str(tmp / "work"),
        "SDLC_LLM_MODEL": "",
        "SDLC_SONAR_URL": "",
        "SDLC_GIT_TOKEN_FILE": "",
        "SDLC_GIT_API_TOKEN_FILE": "",
    }.items():
        monkeypatch.setenv(name, value)
    return rid, token


def test_container_main_runs_over_http(
    sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid, _ = _setup(sqlite_url, session_factory, tmp_path, monkeypatch)
    assert container.main([]) == 0
    assert load(session_factory, rid).status == RunStatus.DONE


def test_container_main_crash_returns_1(
    sqlite_url: str,
    session_factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _setup(sqlite_url, session_factory, tmp_path, monkeypatch, good=False)
    assert container.main([]) == 1
    err = capsys.readouterr().err
    assert "401" in err and "wrong-token-value" not in err
