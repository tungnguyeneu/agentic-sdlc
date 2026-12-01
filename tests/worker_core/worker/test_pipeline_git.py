import re
import subprocess
from pathlib import Path

import pytest

from sdlc_contract.client import StageReport
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

SHA = re.compile(r"^[0-9a-f]{40}$")


def _setup(tmp: Path, **job: str) -> tuple[RecordingClient, object, Path]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, **job)
    factory = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    return client, factory, tmp / "work" / "runs" / "1" / "repo"


def _reports(client: RecordingClient) -> list[StageReport]:
    return [args[1] for args in client.names("stage_finished")]


def test_checkpoint_per_stage(tmp_path: Path) -> None:
    client, factory, repo = _setup(tmp_path)
    assert run_worker(1, client, workspace_factory=factory) is RunStatus.DONE  # type: ignore[arg-type]
    shas = [r.checkpoint_sha for r in _reports(client)]
    assert len(shas) == 9
    assert all(s is not None and SHA.match(s) for s in shas)
    assert len(set(shas)) == 9
    base = run_git(["rev-parse", "main"], repo)
    parents = [run_git(["rev-parse", f"{s}^"], repo) for s in shas]
    assert parents == [base, *shas[:-1]]
    assert run_git(["branch", "--show-current"], repo) == "agent/wi-1"
    assert (repo / ".sdlc" / "dummy" / "pr.md").read_text() == "dummy pr\n"


def _evil(ctx: StageContext) -> StageReport:
    path = ctx.workspace.root / "src" / "test" / "java" / "Evil.java"
    path.write_text("class Evil {}\n")
    return StageReport(stage=ctx.stage, passed=True)


def test_forbidden_path_fails_and_resets(tmp_path: Path) -> None:
    client, factory, repo = _setup(tmp_path)
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: _evil})  # type: ignore[arg-type]
    assert status is RunStatus.FAILED
    last = _reports(client)[-1]
    assert last.stage is Stage.IMPLEMENT
    assert last.summary is not None
    assert last.summary.startswith("diff gate: not allowed: src/test/java/Evil.java")
    assert not (repo / "src" / "test" / "java" / "Evil.java").exists()
    assert run_git(["rev-parse", "HEAD"], repo) == _reports(client)[-2].checkpoint_sha


def _rewrite(ctx: StageContext) -> StageReport:
    subprocess.run(
        ["git", "-c", "user.name=x", "-c", "user.email=x@x", "commit", "--amend", "-q", "-m", "x"],
        cwd=ctx.workspace.root,
        check=True,
        capture_output=True,
    )
    return StageReport(stage=ctx.stage, passed=True)


def test_history_rewrite_fails(tmp_path: Path) -> None:
    client, factory, _ = _setup(tmp_path)
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.BUILD: _rewrite})  # type: ignore[arg-type]
    assert status is RunStatus.FAILED
    summary = _reports(client)[-1].summary
    assert summary is not None
    assert "history rewritten" in summary


def test_missing_base_branch_fails_cleanly(tmp_path: Path) -> None:
    client, factory, _ = _setup(tmp_path, base_branch="nope")
    assert run_worker(1, client, workspace_factory=factory) is RunStatus.FAILED  # type: ignore[arg-type]
    (_, status, error) = client.names("finish_run")[-1]
    assert status is RunStatus.FAILED
    assert error.startswith("workspace setup failed: GitError")
    assert client.names("stage_started") == []


def test_workspace_layout(tmp_path: Path) -> None:
    factory = local_workspace_factory(tmp_path, author_name="a", author_email="a@x")
    job = RecordingClient().job
    ws = factory(job)
    assert ws.root == tmp_path / "runs" / "1" / "repo"
    assert (tmp_path / "runs" / "1" / "repo").is_dir()
    assert (tmp_path / "runs" / "1" / "state").is_dir()
    with pytest.raises(FileExistsError):
        factory(job)


def test_build_file_change_flagged(tmp_path: Path) -> None:
    from sdlc_worker_java.pack import JavaPack

    def implement(ctx: StageContext) -> StageReport:
        path = ctx.workspace.root / "build.gradle"
        path.write_text(path.read_text() + "dependencies { implementation 'org.example:lib:1.0' }\n")
        return StageReport(stage=ctx.stage, passed=True)

    client, factory, _repo = _setup(tmp_path)
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: implement}, pack=JavaPack())  # type: ignore[arg-type]
    assert status is RunStatus.DONE
    artifacts = {a[1]: a[2].decode() for a in client.names("put_artifact")}
    assert "build.gradle" in artifacts["build-files-1.md"]
    warnings = [a[3] for a in client.names("log") if a[2] == "warning"]
    assert "build files changed: build.gradle" in warnings


def test_no_build_file_flag_without_change(tmp_path: Path) -> None:
    from sdlc_worker_java.pack import JavaPack

    client, factory, _repo = _setup(tmp_path)
    assert run_worker(1, client, workspace_factory=factory, pack=JavaPack()) is RunStatus.DONE  # type: ignore[arg-type]
    assert not [a for a in client.names("put_artifact") if a[1].startswith("build-files")]


def _edit_plan(ctx: StageContext) -> StageReport:
    path = ctx.workspace.root / ".sdlc" / "plan.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{}\n")
    return StageReport(stage=ctx.stage, passed=True)


def test_plan_file_protected_after_plan_stage(tmp_path: Path) -> None:
    """The review judges the approved plan's criteria: later stages may not rewrite `.sdlc/plan.json`."""
    client, factory, repo = _setup(tmp_path)
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: _edit_plan})  # type: ignore[arg-type]
    assert status is RunStatus.FAILED
    last = _reports(client)[-1]
    assert last.stage is Stage.IMPLEMENT
    assert last.summary is not None and "protected: .sdlc/plan.json" in last.summary
    client, factory, repo = _setup(tmp_path / "b")
    assert run_worker(1, client, workspace_factory=factory, handlers={Stage.PLAN: _edit_plan}) is RunStatus.DONE  # type: ignore[arg-type]


def test_checkpoint_before(tmp_path: Path) -> None:
    from sdlc_contract.repo_config import RepoConfig
    from sdlc_worker.pipeline import _Paths, _RunLoop

    client, factory, _ = _setup(tmp_path)
    job = client.get_job(1)
    ws = factory(job)  # type: ignore[operator]
    ws.clone(job.repository_url, job.base_branch)
    ws.create_branch(job.run_branch)
    loop = _RunLoop(1, client, job, ws, RepoConfig(), _Paths({}, (), None))
    assert loop.run() is RunStatus.DONE
    shas = {r.stage: r.checkpoint_sha for r in _reports(client)}
    assert loop.checkpoint_before(Stage.TESTS) == shas[Stage.PLAN]
    assert loop.checkpoint_before(Stage.PLAN) == loop.base_sha
    assert loop.checkpoint_before(Stage.PR) == shas[Stage.SONAR]
    loop.last_pushed = shas[Stage.IMPLEMENT]
    assert loop.checkpoint_before(Stage.TESTS) == shas[Stage.IMPLEMENT]  # never behind the pushed commit
    assert loop.checkpoint_before(Stage.SONAR) == shas[Stage.REVIEW]  # a descendant of it: unchanged


def test_descends_survives_cycles(tmp_path: Path) -> None:
    from sdlc_contract.repo_config import RepoConfig
    from sdlc_worker.pipeline import _Paths, _RunLoop

    client, factory, _ = _setup(tmp_path)
    job = client.get_job(1)
    ws = factory(job)  # type: ignore[operator]
    ws.clone(job.repository_url, job.base_branch)
    loop = _RunLoop(1, client, job, ws, RepoConfig(), _Paths({}, (), None))
    loop.parents = {"a": "a", "b": "c", "c": "b"}
    assert not loop._descends("a", "z")
    assert not loop._descends("b", "z")
    assert loop._descends("b", "c")
