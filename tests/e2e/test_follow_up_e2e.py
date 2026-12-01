"""M9 acceptance against the dev Gitea: a follow-up job continues the run branch and updates the same PR, and the
mailbox delivers an `info` and an `instruction` while the job waits at its pre-PR approval.

Needs `uv run python dev/gitea_setup.py` and the SDLC_GIT_* settings (from `.env`):
`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`. Stages are dummies and the gates scripted: no JDK, no LLM.
"""

import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import create_app
from app.core.settings import Settings
from app.launcher.inprocess import client_factory, publisher, run_inline
from sdlc_contract.client import StageReport
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.workspaces import local_workspace_factory
from tests.e2e.test_gitea_e2e import OWNER, REPO, _clean, _pending, gitea, settings  # noqa: F401
from tests.worker_core.worker.test_gate_loop import ScriptedGates

pytestmark = pytest.mark.gitea

REQUEST = "M9 e2e: a job and a follow-up on one PR"
FOLLOW_UP = "add a farewell endpoint"
NOTE = "please keep the README short"
INSTRUCTION = "rename the dummy file"


def implement(ctx: StageContext) -> StageReport:
    """A change per job (and a renamed file once the instruction arrived), inside the default `.sdlc/**` allowlist."""
    renamed = ctx.feedback is not None and INSTRUCTION in ctx.feedback
    name = f"job-{ctx.job.job_id}-renamed.md" if renamed else f"job-{ctx.job.job_id}.md"
    path = ctx.workspace.root / ".sdlc" / "dummy" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    for old in path.parent.glob(f"job-{ctx.job.job_id}*.md"):
        old.unlink()
    path.write_text(f"{ctx.job.request_text}\n")
    return StageReport(stage=ctx.stage, passed=True)


def _approve(api: TestClient, run_id: int, seen: set[int], kind: str) -> dict[str, Any]:
    approval = _pending(api, run_id, seen)
    assert approval["kind"] == kind, approval
    decided = api.post(f"/api/approvals/{approval['id']}/decision", json={"decision": "approve"})
    assert decided.status_code == 200, decided.text
    return approval


def test_follow_up_and_mailbox_on_gitea(
    settings: Settings,  # noqa: F811
    gitea: httpx.Client,  # noqa: F811
    session_factory: sessionmaker[Session],
) -> None:
    url = f"{settings.git_base_url.rstrip('/')}/{OWNER}/{REPO}.git"
    artifact_dir = settings.work_dir / "artifacts"
    worker_fn = functools.partial(
        run_worker,
        workspace_factory=local_workspace_factory(
            settings.work_dir, author_name=settings.git_author_name, author_email=settings.git_author_email
        ),
        handlers={Stage.IMPLEMENT: implement},
        gate_runner=ScriptedGates(),
        human=HumanLoop(poll_s=1),
        publisher=publisher(settings),
    )
    make_client = client_factory(settings, session_factory, artifact_dir)

    def run(run_id: int) -> RunStatus:
        return run_inline(run_id, session_factory, worker_fn, artifact_dir=artifact_dir, make_client=make_client)

    with TestClient(create_app(settings, session_factory)) as api:
        repo = api.post("/api/repositories", json={"name": REPO, "url": url, "autonomy_level": "standard"}).json()
        first = api.post("/api/runs", json={"repository_id": repo["id"], "request_text": REQUEST}).json()
        wi = first["work_item_id"]
        branch = f"agent/wi-{wi}"
        _clean(gitea, branch)
        try:
            with ThreadPoolExecutor(1) as pool:
                seen: set[int] = set()
                # Job 1: plan and pre-PR approvals, then the PR.
                future = pool.submit(run, first["id"])
                _approve(api, first["id"], seen, "plan")
                _approve(api, first["id"], seen, "pre_pr")
                assert future.result(timeout=120) is RunStatus.DONE
                pr_url = api.get(f"/api/runs/{first['id']}").json()["pr_url"]
                assert pr_url

                # Job 2: a follow-up on the same work item.
                second = api.post(f"/api/work-items/{wi}/jobs", json={"request_text": FOLLOW_UP})
                assert second.status_code == 201, second.text
                rid = second.json()["id"]
                future = pool.submit(run, rid)
                _approve(api, rid, seen, "plan")
                pre_pr = _pending(api, rid, seen)
                assert pre_pr["kind"] == "pre_pr"
                for body in ({"type": "info", "body": NOTE}, {"type": "instruction", "body": INSTRUCTION}):
                    assert api.post(f"/api/work-items/{wi}/messages", json=body).status_code == 201
                decided = api.post(f"/api/approvals/{pre_pr['id']}/decision", json={"decision": "approve"})
                assert decided.status_code == 200
                # The instruction re-entered Implement: the content changed, so pre-PR is asked again.
                _approve(api, rid, seen, "pre_pr")
                assert future.result(timeout=120) is RunStatus.DONE, api.get(f"/api/runs/{rid}").json()

            assert api.get(f"/api/runs/{rid}").json()["pr_url"] == pr_url
            prs = [p for p in gitea.get("/pulls", params={"state": "open"}).json() if p["head"]["ref"] == branch]
            assert len(prs) == 1 and prs[0]["html_url"] == pr_url, prs
            pr = prs[0]
            assert pr["title"] == REQUEST
            assert "# Job 1 (initial)" in pr["body"] and "# Job 2 (follow_up)" in pr["body"]
            notes = pr["body"].split("## Notes from humans", 1)[1]
            assert NOTE in notes and INSTRUCTION in notes
            messages = api.get(f"/api/work-items/{wi}/messages").json()
            assert [(m["type"], m["status"]) for m in messages] == [("info", "applied"), ("instruction", "applied")]
            compare = gitea.get(f"/compare/main...{branch}").json()
            assert compare["total_commits"] == 2, [c["commit"]["message"] for c in compare["commits"]]
            print(f"\nPR updated by the follow-up job: {pr_url}")
        finally:
            _clean(gitea, branch)
