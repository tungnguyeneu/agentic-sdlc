"""M8 acceptance: the same end-to-end run in a worker container, and no secret in the container or the logs.

The control plane runs on the host (127.0.0.1:8198, `launcher=docker`); the worker image is `:test` (built by the
session fixture). The sample repository on the dev Gitea goes through real Gradle gates in the container and ends in
a PR. Needs Docker, `dev/gitea_setup.py` and the SDLC_GIT_* settings; a few minutes:
`SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1 uv run pytest -m docker -s`.
"""

import json
import os
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from sqlalchemy import select

from sdlc_contract.secrets import read_secret_file
from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.base import Base
from sdlc_control_plane.db.models import LogLine
from sdlc_control_plane.db.session import make_engine, make_session_factory, session_scope
from sdlc_control_plane.launcher.docker import DockerLauncher, container_name, repo_key
from tests.integration.docker.conftest import TEST_TAG

pytestmark = [pytest.mark.docker, pytest.mark.gitea]

PORT = 8198
OWNER, REPO = "sdlc", "spring-sample"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        database_url=f"sqlite:///{tmp_path / 'cp.db'}",
        work_dir=tmp_path / "work",
        launcher="docker",
        worker_image_tag=TEST_TAG,
        control_plane_url=f"http://127.0.0.1:{PORT}",
        dispatch_interval_s=0.5,
        llm_model=None,
        sonar_url=None,
    )
    if s.git_token_file is None or s.git_api_token_file is None:
        pytest.skip("set SDLC_GIT_TOKEN_FILE and SDLC_GIT_API_TOKEN_FILE (dev/gitea_setup.py)")
    return s


@pytest.fixture
def control_plane(settings: Settings) -> Iterator[DockerLauncher]:
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    app = create_app(settings, make_session_factory(engine))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.1)
    launcher = app.state.launcher.launchers["docker"]  # the router's docker launcher
    assert isinstance(launcher, DockerLauncher)
    launcher.keep_containers = True  # for `docker inspect` below
    try:
        yield launcher
    finally:
        server.should_exit = True
        thread.join(30)
        engine.dispose()


def _secret_values(settings: Settings) -> list[str]:
    files = (settings.llm_api_key_file, settings.sonar_token_file, settings.git_token_file, settings.git_api_token_file)
    values = []
    for path in files:
        if path is not None and path.is_file():
            values.append(read_secret_file(path).get_secret_value())
    return values


def _gitea(settings: Settings) -> httpx.Client:
    assert settings.git_api_token_file is not None
    token = read_secret_file(settings.git_api_token_file).get_secret_value()
    return httpx.Client(
        base_url=f"{settings.git_base_url.rstrip('/')}/api/v1/repos/{OWNER}/{REPO}",
        headers={"Authorization": f"token {token}"},
        timeout=10,
    )


def _clean(gitea: httpx.Client, branch: str) -> None:
    for pr in gitea.get("/pulls", params={"state": "open", "limit": 50}).json():
        if pr["head"]["ref"] == branch:
            gitea.patch(f"/pulls/{pr['number']}", json={"state": "closed"})
    gitea.delete(f"/branches/{branch}")


def test_run_in_docker_worker(
    settings: Settings, control_plane: DockerLauncher, worker_image: str, java_build_cache: Path
) -> None:
    url = f"{settings.git_base_url.rstrip('/')}/{OWNER}/{REPO}.git"
    # Reuse the Java tests' Gradle cache (distribution and dependencies) as this repository's cache.
    cache = settings.work_dir / "cache" / repo_key(url)
    cache.parent.mkdir(parents=True)
    cache.symlink_to(java_build_cache, target_is_directory=True)
    api = httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=30)
    gitea = _gitea(settings)
    repo = api.post("/api/repositories", json={"name": REPO, "url": url, "autonomy_level": "autonomous"}).json()
    run = api.post("/api/runs", json={"repository_id": repo["id"], "request_text": "M8: a run in a container"}).json()
    branch = f"agent/wi-{run['work_item_id']}"
    _clean(gitea, branch)
    name = container_name(run["id"])
    started = time.monotonic()
    try:
        deadline = started + 15 * 60
        body = run
        while (
            body["status"] not in ("DONE", "FAILED", "CANCELLED", "INTERRUPTED", "ESCALATED")
            and time.monotonic() < deadline
        ):
            time.sleep(2)
            body = api.get(f"/api/runs/{run['id']}").json()
        print(f"\nrun {run['id']}: {body['status']} in {time.monotonic() - started:.0f} s; PR {body['pr_url']}")
        for stage in body["stages"]:
            print(f"  {stage['stage']:<10} {stage['status']:<7} {stage['summary']!r}")
        assert body["status"] == "DONE", body

        prs = [p for p in gitea.get("/pulls", params={"state": "open"}).json() if p["head"]["ref"] == branch]
        assert len(prs) == 1 and body["pr_url"] == prs[0]["html_url"]

        secrets = _secret_values(settings)
        assert secrets, "no secret files configured"
        inspect = json.loads(
            subprocess.run(["docker", "inspect", name], capture_output=True, text=True, check=True).stdout
        )[0]
        env = "\n".join(inspect["Config"]["Env"])
        assert not [s for s in secrets if s in env]
        assert "GIT_API_TOKEN" not in env
        secret_mounts = [m for m in inspect["Mounts"] if m["Destination"].startswith("/run/secrets/")]
        assert all(not m["RW"] for m in secret_mounts)
        assert str(settings.git_api_token_file) not in json.dumps(inspect["Mounts"])
        assert inspect["HostConfig"]["ReadonlyRootfs"] and inspect["HostConfig"]["CapDrop"] == ["ALL"]
        assert inspect["Config"]["User"] == f"{os.getuid()}:{os.getgid()}"
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=True)
        assert not [s for s in secrets if s in logs.stdout + logs.stderr]
        engine = make_engine(settings.database_url)
        with session_scope(make_session_factory(engine)) as s:
            texts = "\n".join(s.scalars(select(LogLine.text).where(LogLine.run_id == run["id"])))
        engine.dispose()
        assert texts and not [s for s in secrets if s in texts]
        repo_dir = settings.work_dir / "runs" / str(run["id"]) / "repo"
        assert repo_dir.stat().st_uid == os.getuid()
    finally:
        _clean(gitea, branch)
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        api.close()
        gitea.close()
