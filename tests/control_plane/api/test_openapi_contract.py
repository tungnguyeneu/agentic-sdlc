import json
from pathlib import Path

from sdlc_control_plane.api.contract import internal_openapi_json
from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.core.settings import Settings

OPENAPI = Path(__file__).resolve().parents[3] / "packages" / "contract" / "openapi.json"


def test_openapi_file_matches_internal_api() -> None:
    app = create_app(Settings(_env_file=None, dispatcher_enabled=False, web_dir=None))
    assert OPENAPI.is_file(), "run `uv run python dev/contract_files.py --write`"
    assert OPENAPI.read_text() == internal_openapi_json(app) + "\n", "run `uv run python dev/contract_files.py --write`"


def test_internal_openapi_has_only_internal_paths() -> None:
    app = create_app(Settings(_env_file=None, dispatcher_enabled=False, web_dir=None))
    doc = json.loads(internal_openapi_json(app))
    assert doc["paths"] and all(path.startswith("/internal/v1/") for path in doc["paths"])
    assert "/internal/v1/runs/{run_id}/job" in doc["paths"]
