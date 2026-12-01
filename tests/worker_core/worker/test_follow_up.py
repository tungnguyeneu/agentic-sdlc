"""Follow-up jobs start from the pushed run branch (M9 design decision 7)."""

from pathlib import Path

from sdlc_contract.client import StageReport
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.publish import Publisher
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.worker.test_approvals_flow import Recorder
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

ALLOWLISTS = {Stage.IMPLEMENT: (".sdlc/**", "src/main/**")}


def _implement(name: str):  # type: ignore[no-untyped-def]
    def implement(ctx: StageContext) -> StageReport:
        path = ctx.workspace.root / "src" / "main" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{name}\n")
        return StageReport(stage=ctx.stage, passed=True)

    return implement


def _job(tmp: Path, url: str, n: int, kind: str, file: str) -> tuple[RunStatus, RecordingClient, Recorder]:
    client = RecordingClient(repository_url=url, autonomy="autonomous", kind=kind)
    factory = local_workspace_factory(tmp / f"work{n}", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    recorder = Recorder()
    status = run_worker(
        n,
        client,
        workspace_factory=factory,
        handlers={**recorder.handlers(), Stage.IMPLEMENT: _implement(file)},
        allowlists=ALLOWLISTS,
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None),
    )
    return status, client, recorder


def _log(remote: str, rev: str) -> list[str]:
    return run_git(["--git-dir", remote, "log", "--format=%s", rev], Path(remote).parent).splitlines()


def test_follow_up_starts_from_pushed_branch(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    remote = url.removeprefix("file://")
    assert _job(tmp_path, url, 1, "initial", "first.txt")[0] is RunStatus.DONE
    first_tip = run_git(["--git-dir", remote, "rev-parse", "agent/wi-1"], tmp_path).strip()
    status, client, recorder = _job(tmp_path, url, 2, "follow_up", "second.txt")
    assert status is RunStatus.DONE, client.names("finish_run")
    (plan_ctx,) = recorder.ran(Stage.PLAN)
    assert (plan_ctx.workspace.root / "src" / "main" / "first.txt").is_file()
    assert run_git(["--git-dir", remote, "merge-base", "--is-ancestor", first_tip, "agent/wi-1"], tmp_path) == ""
    assert len(_log(remote, "main..agent/wi-1")) == 2
    files = run_git(["--git-dir", remote, "ls-tree", "-r", "--name-only", "agent/wi-1"], tmp_path).split()
    assert {"src/main/first.txt", "src/main/second.txt"} <= set(files)
    main_head = run_git(["--git-dir", remote, "rev-parse", "main"], tmp_path).strip()
    assert plan_ctx.base_sha == main_head


def test_follow_up_after_base_moved(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    remote = url.removeprefix("file://")
    assert _job(tmp_path, url, 1, "initial", "first.txt")[0] is RunStatus.DONE
    fork = run_git(["--git-dir", remote, "rev-parse", "main"], tmp_path).strip()
    clone = tmp_path / "human"
    run_git(["clone", "--quiet", url, str(clone)], tmp_path)
    (clone / "NEWS.md").write_text("news\n")
    run_git(["add", "NEWS.md"], clone)
    run_git(["-c", "user.name=h", "-c", "user.email=h@x", "commit", "--quiet", "-m", "news"], clone)
    run_git(["push", "--quiet", "origin", "main"], clone)
    status, client, recorder = _job(tmp_path, url, 2, "follow_up", "second.txt")
    assert status is RunStatus.DONE, client.names("finish_run")
    (plan_ctx,) = recorder.ran(Stage.PLAN)
    assert plan_ctx.base_sha == fork
    assert len(_log(remote, f"{fork}..agent/wi-1")) == 2
    assert not (plan_ctx.workspace.root / "NEWS.md").exists()  # no rebase in V1


def test_follow_up_without_branch_fails(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    status, client, _ = _job(tmp_path, url, 2, "follow_up", "second.txt")
    assert status is RunStatus.FAILED
    (_run, final, error) = client.names("finish_run")[-1]
    assert final is RunStatus.FAILED and "run branch agent/wi-1 not found" in (error or "")


def test_follow_up_after_human_push(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    remote = url.removeprefix("file://")
    assert _job(tmp_path, url, 1, "initial", "first.txt")[0] is RunStatus.DONE
    clone = tmp_path / "human"
    run_git(["clone", "--quiet", "--branch", "agent/wi-1", url, str(clone)], tmp_path)
    (clone / "README-human.md").write_text("by hand\n")
    run_git(["add", "README-human.md"], clone)
    run_git(["-c", "user.name=h", "-c", "user.email=h@x", "commit", "--quiet", "-m", "human"], clone)
    run_git(["push", "--quiet", "origin", "agent/wi-1"], clone)
    human_tip = run_git(["--git-dir", remote, "rev-parse", "agent/wi-1"], tmp_path).strip()
    status, client, recorder = _job(tmp_path, url, 2, "follow_up", "second.txt")
    assert status is RunStatus.DONE, client.names("finish_run")
    (plan_ctx,) = recorder.ran(Stage.PLAN)
    assert (plan_ctx.workspace.root / "README-human.md").is_file()
    assert run_git(["--git-dir", remote, "merge-base", "--is-ancestor", human_tip, "agent/wi-1"], tmp_path) == ""
