"""A throwaway control plane for the Playwright UI test (M7 design decision 12).

SQLite, a `file://` remote with a fake Gradle wrapper (so the real gates pass without a JDK), no LLM, no Sonar, no
Git API token; the dispatcher on, runs in local `sdlc-worker` subprocesses. It serves the built UI. Started by
`web/playwright.config.ts`:
`uv run python dev/ui_e2e_server.py [--port 8199] [--work-dir web/e2e/.work]`.
"""

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI  # noqa: E402

from sdlc_control_plane.api.main import create_app  # noqa: E402
from sdlc_control_plane.core.settings import Settings  # noqa: E402
from sdlc_control_plane.db.base import Base  # noqa: E402
from sdlc_control_plane.db.session import make_engine, make_session_factory  # noqa: E402

DEFAULT_WORK_DIR = ROOT / "web" / "e2e" / ".work"
DEFAULT_WEB_DIR = ROOT / "web" / "dist" / "web" / "browser"


def build(work_dir: Path, *, web_dir: Path = DEFAULT_WEB_DIR, port: int = 8199) -> tuple[FastAPI, str, Settings]:
    """A fresh work dir, database and remote; returns the app, the remote URL and the settings."""
    from tests.control_plane.launcher.helpers import remote_url

    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True)
    url = remote_url(work_dir)
    (work_dir / "remote-url").write_text(url)
    database_url = f"sqlite:///{work_dir / 'e2e.db'}"
    engine = make_engine(database_url)
    Base.metadata.create_all(engine)
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        work_dir=work_dir / "work",
        dispatch_interval_s=0.2,
        web_dir=web_dir,
        llm_model=None,
        sonar_url=None,
        git_token_file=None,
        git_api_token_file=None,
        launcher="local",
        launchers="local",
        local_worker_cmd=str(Path(sys.executable).with_name("sdlc-worker")),
        control_plane_url=f"http://127.0.0.1:{port}",
    )
    return create_app(settings, make_session_factory(engine)), url, settings


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8199)
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR)
    args = parser.parse_args(argv)
    app, url, _ = build(args.work_dir.resolve(), port=args.port)
    print(f"remote {url}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
