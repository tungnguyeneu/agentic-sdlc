"""M6 acceptance against the dev Gitea: a supervised run waits for the plan, takes a change request, is approved
through the public API, pushes `agent/wi-<n>` with the bot token and opens a real PR with the API token.

Needs `uv run python dev/gitea_setup.py` and the SDLC_GIT_* settings (from `.env`):
`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`. Stages are dummies and the gates scripted: no JDK, no LLM.
"""

import functools
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import create_app
from app.core.settings import Settings
from app.launcher.inprocess import client_factory, publisher, run_inline
from sdlc_contract.secrets import read_secret_file
from sdlc_contract.states import RunStatus
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import run_worker
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.worker.test_gate_loop import ScriptedGates

pytestmark = pytest.mark.gitea

OWNER, REPO = "sdlc", "spring-sample"
REQUEST = "M6 e2e: a dummy change through the human loop"


@pytest.fixture
def settings(tmp_path: Path, sqlite_url: str) -> Settings:
    s = Settings(work_dir=tmp_path / "work", database_url=sqlite_url, dispatcher_enabled=False, llm_model=None)
    if s.git_token_file is None or s.git_api_token_file is None:
        pytest.skip("set SDLC_GIT_TOKEN_FILE and SDLC_GIT_API_TOKEN_FILE (dev/gitea_setup.py)")
    return s


@pytest.fixture
def gitea(settings: Settings) -> Iterator[httpx.Client]:
    assert settings.git_api_token_file is not None
    token = read_secret_file(settings.git_api_token_file, "Git API token file")
    with httpx.Client(
        base_url=f"{settings.git_base_url.rstrip('/')}/api/v1/repos/{OWNER}/{REPO}",
        headers={"Authorization": f"token {token.get_secret_value()}"},
        timeout=10,
    ) as http:
        yield http


def _clean(http: httpx.Client, branch: str) -> None:
    """No open PR and no branch left from an earlier run: run ids restart at 1 in each test database."""
    for pr in http.get("/pulls", params={"state": "open", "limit": 50}).json():
        if pr["head"]["ref"] == branch:
            http.patch(f"/pulls/{pr['number']}", json={"state": "closed"})
    http.delete(f"/branches/{branch}")


def _pending(api: TestClient, run_id: int, seen: set[int], timeout_s: float = 60) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        body = api.get(f"/api/runs/{run_id}").json()
        pending = body["pending_approval_id"]
        if pending is not None and pending not in seen:
            seen.add(pending)
            approval: dict[str, Any] = api.get(f"/api/approvals/{pending}").json()
            return approval
        assert body["status"] not in ("DONE", "FAILED", "CANCELLED", "INTERRUPTED", "PARKED"), body
        time.sleep(0.1)
    raise AssertionError("no approval request")


def test_gitea_pr_flow(settings: Settings, gitea: httpx.Client, session_factory: sessionmaker[Session]) -> None:
    url = f"{settings.git_base_url.rstrip('/')}/{OWNER}/{REPO}.git"
    artifact_dir = settings.work_dir / "artifacts"
    worker_fn = functools.partial(
        run_worker,
        workspace_factory=local_workspace_factory(
            settings.work_dir, author_name=settings.git_author_name, author_email=settings.git_author_email
        ),
        gate_runner=ScriptedGates(),
        human=HumanLoop(poll_s=1),
        publisher=publisher(settings),
    )
    with TestClient(create_app(settings, session_factory)) as api:
        repo = api.post("/api/repositories", json={"name": REPO, "url": url}).json()
        run = api.post("/api/runs", json={"repository_id": repo["id"], "request_text": REQUEST}).json()
        branch = f"agent/wi-{run['work_item_id']}"
        _clean(gitea, branch)
        try:
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(
                    run_inline,
                    run["id"],
                    session_factory,
                    worker_fn,
                    artifact_dir=artifact_dir,
                    make_client=client_factory(settings, session_factory, artifact_dir),
                )
                seen: set[int] = set()
                plan = _pending(api, run["id"], seen)
                assert plan["kind"] == "plan"
                changes = {"decision": "request_changes", "reentry_stage": "plan", "comment": "once more"}
                assert api.post(f"/api/approvals/{plan['id']}/decision", json=changes).status_code == 200
                for kind in ("plan", "tests", "pre_pr"):
                    approval = _pending(api, run["id"], seen)
                    assert approval["kind"] == kind
                    decided = api.post(f"/api/approvals/{approval['id']}/decision", json={"decision": "approve"})
                    assert decided.status_code == 200, decided.text
                status = future.result(timeout=120)
            body = api.get(f"/api/runs/{run['id']}").json()
            assert status is RunStatus.DONE, body
            prs = [p for p in gitea.get("/pulls", params={"state": "open"}).json() if p["head"]["ref"] == branch]
            assert len(prs) == 1, prs
            pr = prs[0]
            assert (pr["base"]["ref"], pr["title"]) == ("main", REQUEST)
            assert body["pr_url"] == pr["html_url"]
            print(f"\nPR opened: {pr['html_url']}")
        finally:
            _clean(gitea, branch)
