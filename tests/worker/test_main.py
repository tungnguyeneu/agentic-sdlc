from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core.settings import get_settings
from app.core.states import RunStatus
from app.db.session import make_engine, make_session_factory
from app.worker.main import main
from tests.launcher.helpers import load, queue_run, remote_url


@pytest.fixture
def fresh_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_main_runs_queued_run(
    sqlite_url: str, monkeypatch: pytest.MonkeyPatch, fresh_settings: None, tmp_path: Path
) -> None:
    monkeypatch.setenv("SDLC_DATABASE_URL", sqlite_url)
    monkeypatch.setenv("SDLC_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("SDLC_GIT_API_TOKEN_FILE", "")  # a file:// remote: no PR to open
    engine = make_engine(sqlite_url)
    factory = make_session_factory(engine)
    try:
        rid = queue_run(factory, remote_url(tmp_path), autonomy="autonomous")  # nobody answers approvals here
        assert main(["--run-id", str(rid)]) == 0
        assert load(factory, rid).status == RunStatus.DONE
    finally:
        engine.dispose()
