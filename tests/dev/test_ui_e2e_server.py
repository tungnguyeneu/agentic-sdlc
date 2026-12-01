"""The throwaway control plane the Playwright test drives (M7 design decision 12)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from fastapi.testclient import TestClient

SCRIPT = Path(__file__).resolve().parents[2] / "dev" / "ui_e2e_server.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ui_e2e_server", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ui_e2e_server"] = module
    spec.loader.exec_module(module)
    return module


def test_build_app(tmp_path: Path) -> None:
    m = _load()
    (tmp_path / "stale").mkdir(parents=True)
    work = tmp_path / "stale"
    (work / "old.txt").write_text("x")
    app, url, settings = m.build(work, web_dir=tmp_path / "no-build")
    assert not (work / "old.txt").exists()  # wiped
    assert (work / "remote-url").read_text() == url and url.startswith("file://")
    assert settings.dispatcher_enabled and settings.llm_model is None and settings.sonar_url is None
    assert settings.git_api_token_file is None and settings.git_token_file is None
    assert settings.web_dir == tmp_path / "no-build"
    with TestClient(app) as client:
        assert client.get("/api/runs").json() == []
