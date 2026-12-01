"""The PR stage: pre-PR approval, squash, pre-push gate, push and PR (M6 design decisions 8–10)."""

from pathlib import Path
from typing import Any

from sdlc_contract.client import StageReport
from sdlc_contract.human import Decision, HumanDecision, RequestKind
from sdlc_contract.plan import PlanDoc
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.publish import MAX_PR_BODY_CHARS, Publisher, pr_text
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.gates.test_plan_gate import VALID
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.worker.test_approvals_flow import Recorder, approve
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

D = Decision
SECRET = "very-secret-llm-key-0123456789"
ALLOWLISTS = {Stage.IMPLEMENT: (".sdlc/**", "src/main/**")}


def _run(
    tmp: Path,
    decisions: list[Any],
    *,
    implement: Any = None,
    publisher: Publisher | None = None,
    **job: Any,
) -> tuple[RunStatus, RecordingClient, str]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, decisions=decisions, **job)
    factory = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    handlers = Recorder().handlers()
    if implement is not None:
        handlers[Stage.IMPLEMENT] = implement
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers=handlers,
        allowlists=ALLOWLISTS,
        human=HumanLoop(poll_s=0),
        publisher=publisher or Publisher(username=None, token_file=None, secret_files=()),
    )
    return status, client, url.removeprefix("file://")


def _remote_branch(remote: str, tmp: Path) -> str | None:
    out = run_git(["--git-dir", remote, "branch", "--list", "agent/wi-1"], tmp)
    return out.strip() or None


def _pr_report(client: RecordingClient) -> StageReport:
    return [a[1] for a in client.names("stage_finished") if a[1].stage is Stage.PR][-1]


def test_pr_text_template() -> None:
    job = RecordingClient().job
    plan = PlanDoc.model_validate(VALID)
    summaries = {Stage.BUILD: "build: 3 tests passed", Stage.REVIEW: "review: approved", Stage.SONAR: "sonar ok"}
    title, body = pr_text(job, plan, summaries, ["sonar-hotspots-1.md"], ["build.gradle"])
    assert title == "Farewell"
    for header in (
        "## Request",
        "## Acceptance criteria",
        "## Quality gates",
        "## Review summary",
        "## Build files changed",
        "## Security hotspots",
    ):
        assert header in body
    assert "- AC-1: farewell('Bob') returns 'Goodbye, Bob!'" in body
    assert "- build: build: 3 tests passed" in body
    assert "- build.gradle" in body
    assert "sonar-hotspots-1.md" in body
    assert "agent/wi-1" in body and "run 1" in body.lower()
    long_plan = PlanDoc.model_validate(dict(VALID, title="x" * 200))
    long_job = RecordingClient().job.__class__(**{**job.__dict__, "request_text": "y" * 100_000})
    title, body = pr_text(long_job, long_plan, {}, [], [])
    assert len(title) <= 72
    assert len(body) <= MAX_PR_BODY_CHARS
    title, _ = pr_text(long_job, None, {}, [], [])
    assert title.startswith("y") and len(title) <= 72


def test_pr_text_notes() -> None:
    job = RecordingClient().job
    _, body = pr_text(job, None, {}, [], [], notes=["use UTC", "## not a heading\nsecond line"])
    assert "## Notes from humans\n\n- use UTC\n- ## not a heading second line" in body
    _, plain = pr_text(job, None, {}, [], [])
    assert "Notes from humans" not in plain


def test_pr_stage_pushes_after_approval(tmp_path: Path) -> None:
    status, client, remote = _run(tmp_path, [approve(), approve(), approve()])
    assert status is RunStatus.DONE
    assert [r.kind for r in client.requests] == [RequestKind.PLAN, RequestKind.TESTS, RequestKind.PRE_PR]
    pre_pr = client.requests[-1]
    assert pre_pr.artifacts == (("diff.patch", 1), ("pr.md", 1), ("changes.json", 2))  # 1: tests approval
    changes = [a[2] for a in client.names("put_artifact") if a[1] == "changes.json"][-1]
    assert ".sdlc/plan.json" in changes.decode()
    assert pre_pr.options == (D.APPROVE, D.REQUEST_CHANGES, D.ABORT)
    assert run_git(["--git-dir", remote, "rev-list", "--count", "main..agent/wi-1"], tmp_path) == "1"
    assert run_git(["--git-dir", remote, "log", "-1", "--format=%s", "agent/wi-1"], tmp_path) == "Farewell"
    files = run_git(["--git-dir", remote, "show", "--name-only", "--format=", "agent/wi-1"], tmp_path).splitlines()
    assert ".sdlc/plan.json" in files
    assert len(client.opened) == 1 and client.opened[0][0] == "Farewell"
    report = _pr_report(client)
    assert report.passed and report.summary is not None and report.summary.startswith("pr: pushed")
    sha = run_git(["--git-dir", remote, "rev-parse", "agent/wi-1"], tmp_path)
    assert report.checkpoint_sha == sha
    assert client.names("finish_run") == [(1, RunStatus.DONE, None)]
    names = [a[1] for a in client.names("put_artifact")]
    assert {"diff.patch", "pr.md"} <= set(names)


def test_pr_stage_request_changes_reenters_implement(tmp_path: Path) -> None:
    changes = HumanDecision(D.REQUEST_CHANGES, comment="rename it", actor="me")
    status, client, remote = _run(tmp_path, [approve(), approve(), changes, approve()])
    assert status is RunStatus.DONE
    started = [a[1] for a in client.names("stage_started")]
    assert started.count(Stage.IMPLEMENT) == 2 and started.count(Stage.BUILD) == 2
    assert started.count(Stage.TESTS) == 1
    assert [r.kind for r in client.requests] == [
        RequestKind.PLAN,
        RequestKind.TESTS,
        RequestKind.PRE_PR,
        RequestKind.PRE_PR,
    ]
    assert len(client.opened) == 1
    assert run_git(["--git-dir", remote, "rev-list", "--count", "main..agent/wi-1"], tmp_path) == "1"
    failed_pr = [a[1] for a in client.names("stage_finished") if a[1].stage is Stage.PR][0]
    assert not failed_pr.passed and failed_pr.summary == "changes requested: re-entering implement"


def test_pr_stage_abort_pushes_nothing(tmp_path: Path) -> None:
    status, client, remote = _run(tmp_path, [approve(), approve(), HumanDecision(D.ABORT, actor="me")])
    assert status is RunStatus.CANCELLED
    assert _remote_branch(remote, tmp_path) is None
    assert client.opened == []
    assert client.names("finish_run") == []


def test_pr_stage_secret_in_diff_blocks_push(tmp_path: Path) -> None:
    key = tmp_path / "llm.key"
    key.write_text(SECRET + "\n")

    def leak(ctx: StageContext) -> StageReport:
        path = ctx.workspace.root / "src" / "main" / "S.java"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'class S {{ String k = "{SECRET}"; }}\n')
        return StageReport(stage=ctx.stage, passed=True)

    publisher = Publisher(username=None, token_file=None, secret_files=(key, tmp_path / "missing.token"))
    status, client, remote = _run(tmp_path, [], implement=leak, publisher=publisher, autonomy="autonomous")
    assert status is RunStatus.FAILED
    report = _pr_report(client)
    assert report.summary is not None and "exact secret value 0" in report.summary
    assert all(SECRET not in str(call) for call in client.calls if call[0] != "put_artifact")
    assert _remote_branch(remote, tmp_path) is None
    assert client.opened == []


def test_autonomous_pushes_without_request(tmp_path: Path) -> None:
    status, client, remote = _run(tmp_path, [], autonomy="autonomous")
    assert status is RunStatus.DONE
    assert client.requests == []
    assert _remote_branch(remote, tmp_path) is not None
    assert len(client.opened) == 1
