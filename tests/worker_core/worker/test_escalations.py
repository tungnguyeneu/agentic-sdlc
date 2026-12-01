"""Escalation actions: retry with a hint, fix by hand, abort (M6 design decision 11)."""

from pathlib import Path
from typing import Any

from sdlc_contract.client import StageReport
from sdlc_contract.human import Decision, HumanDecision, HumanRequest, RequestKind
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.agents.base import AgentUsage
from sdlc_worker.agents.triage import Triage
from sdlc_worker.gates.base import GateResult
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.publish import Publisher
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.worker.test_approvals_flow import Recorder, approve
from tests.worker_core.worker.test_gate_loop import ScriptedGates
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

D = Decision
APP = "src/main/java/com/example/App.java"
ALLOWLISTS = {Stage.IMPLEMENT: (".sdlc/**", "src/main/**")}
STYLE_CAPPED = {Stage.STYLE: [False] * 4}  # the default cap is 3


class Implementer:
    def __init__(self, path: str = APP, tokens: int = 0) -> None:
        self.path = path
        self.tokens = tokens
        self.contexts: list[StageContext] = []

    def __call__(self, ctx: StageContext) -> StageReport:
        self.contexts.append(ctx)
        target = ctx.workspace.root / self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"// implement attempt {ctx.attempt}\n")
        return StageReport(stage=ctx.stage, passed=True, input_tokens=self.tokens or None)


class HeadRecordingGates(ScriptedGates):
    def __init__(self, script: Any = None) -> None:
        super().__init__(script)
        self.heads: list[tuple[Stage, str]] = []

    def __call__(self, stage: Stage, ctx: StageContext) -> GateResult:
        self.heads.append((stage, ctx.workspace.head()))
        return super().__call__(stage, ctx)


def _run(
    tmp: Path,
    decisions: list[Any],
    *,
    gates: ScriptedGates,
    implementer: Implementer | None = None,
    triage: Any = None,
    autonomy: str = "autonomous",
    **job: Any,
) -> tuple[RunStatus, RecordingClient, str, Implementer]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, decisions=decisions, autonomy=autonomy, **job)
    factory = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    implementer = implementer or Implementer()
    handlers = {**Recorder().handlers(), Stage.IMPLEMENT: implementer}
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers=handlers,
        allowlists=ALLOWLISTS,
        gate_runner=gates,
        triage=triage,
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None, secret_files=()),
    )
    return status, client, url, implementer


def _kinds(client: RecordingClient) -> list[RequestKind]:
    return [r.kind for r in client.requests]


def _remote(url: str) -> str:
    return url.removeprefix("file://")


def _human_commit(tmp: Path, url: str, path: str, content: str) -> str:
    """Another clone pushes a human commit to the run branch, as a person fixing it by hand would."""
    other = tmp / f"human-{len(list(tmp.glob('human-*')))}"
    run_git(["clone", "-q", "--branch", "agent/wi-1", url, str(other)], tmp)
    target = other / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    run_git(["add", "-A"], other)
    run_git(["-c", "user.name=Human", "-c", "user.email=h@x", "commit", "-q", "-m", "fix by hand"], other)
    run_git(["push", "-q", "origin", "agent/wi-1"], other)
    return run_git(["rev-parse", "HEAD"], other)


def _failed_summary(client: RecordingClient) -> str:
    finish = client.names("finish_run")
    assert finish and finish[-1][1] is RunStatus.FAILED, finish
    return str(finish[-1][2])


def test_cap_escalation_retry_with_hint(tmp_path: Path) -> None:
    retry = HumanDecision(D.RETRY, comment="use final", actor="me")
    status, client, _, implementer = _run(tmp_path, [retry], gates=ScriptedGates(STYLE_CAPPED))
    assert status is RunStatus.DONE
    assert _kinds(client) == [RequestKind.ESCALATION]
    escalation = client.requests[0]
    assert escalation.stage is Stage.STYLE
    assert escalation.suggested_reentry is Stage.IMPLEMENT
    assert escalation.options == (D.RETRY, D.FIX_BY_HAND, D.ABORT)
    assert escalation.summary == "style: 1 violation(s)"
    assert ("feedback-4.md", 1) in escalation.artifacts
    last = implementer.contexts[-1]
    assert last.feedback is not None
    assert "## Hint from a human" in last.feedback and "use final" in last.feedback


def test_escalation_without_human_ends_worker(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url)
    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    status = run_worker(1, client, workspace_factory=factory, gate_runner=ScriptedGates(STYLE_CAPPED), human=None)
    assert status is RunStatus.ESCALATED
    assert client.requests == []


def test_token_budget_escalation_retry_resets_tokens(tmp_path: Path) -> None:
    config = {"budgets": {"max_tokens": 1000}}
    status, client, _, _ = _run(
        tmp_path,
        [HumanDecision(D.RETRY, actor="me")],
        gates=ScriptedGates({Stage.BUILD: [False]}),
        implementer=Implementer(tokens=700),
        config=config,
    )
    assert status is RunStatus.DONE
    assert _kinds(client) == [RequestKind.ESCALATION]
    assert client.requests[0].summary == "token budget exceeded: 1400 > 1000"
    assert client.requests[0].suggested_reentry is Stage.IMPLEMENT


def test_triage_escalation_suggests_tests(tmp_path: Path) -> None:
    def triage(ctx: StageContext, gate: GateResult) -> tuple[Triage | None, AgentUsage]:
        return Triage(category="test_bug", reason="assertion is wrong"), AgentUsage(0, 0, 0.0)

    status, client, _, _ = _run(
        tmp_path,
        [HumanDecision(D.ABORT, actor="me")],
        gates=ScriptedGates({Stage.BUILD: [False]}),
        triage=triage,
        config={"optional_gates": {"triage": True}},
    )
    assert status is RunStatus.CANCELLED
    assert client.requests[0].suggested_reentry is Stage.TESTS
    assert client.requests[0].summary == "triage: test_bug: assertion is wrong"
    assert client.names("finish_run") == []


def test_fix_by_hand_resume(tmp_path: Path) -> None:
    url_box: list[str] = []
    pushed: dict[str, str] = {}

    def resume(request: HumanRequest) -> HumanDecision:
        remote = _remote(url_box[0])
        pushed["bot"] = run_git(["--git-dir", remote, "rev-parse", "agent/wi-1"], tmp_path)
        assert "agent/wi-1" in request.summary and pushed["bot"][:12] in request.summary
        assert request.options == (D.RESUME, D.ABORT)
        pushed["human"] = _human_commit(tmp_path, url_box[0], APP, "// fixed by hand\n")
        return HumanDecision(D.RESUME, reentry_stage=Stage.BUILD, actor="me")

    gates = HeadRecordingGates({**STYLE_CAPPED, Stage.COVERAGE: [False]})
    status, client = _with_url(tmp_path, url_box, [HumanDecision(D.FIX_BY_HAND, actor="me"), resume], gates=gates)
    assert _kinds(client) == [RequestKind.ESCALATION, RequestKind.MANUAL_FIX]
    assert (Stage.BUILD, pushed["human"]) in gates.heads  # BUILD ran on the human's commit
    # COVERAGE then fails once: IMPLEMENT re-runs and writes the human's file, which agents may no longer touch.
    assert status is RunStatus.FAILED
    assert "protected: " + APP in _failed_summary(client)


def test_resume_rejects_diverged_branch(tmp_path: Path) -> None:
    url_box: list[str] = []

    def force_reset(request: HumanRequest) -> HumanDecision:
        remote = _remote(url_box[0])
        main = run_git(["--git-dir", remote, "rev-parse", "main"], tmp_path)
        run_git(["--git-dir", remote, "update-ref", "refs/heads/agent/wi-1", main], tmp_path)
        return HumanDecision(D.RESUME, actor="me")

    status, client = _with_url(tmp_path, url_box, [HumanDecision(D.FIX_BY_HAND, actor="me"), force_reset])
    assert status is RunStatus.FAILED
    assert "does not descend from the pushed commit" in _failed_summary(client)


def test_resume_rejects_protected_human_change(tmp_path: Path) -> None:
    url_box: list[str] = []

    def touch_workflow(request: HumanRequest) -> HumanDecision:
        _human_commit(tmp_path, url_box[0], ".gitea/workflows/x.yml", "on: push\n")
        return HumanDecision(D.RESUME, actor="me")

    status, client = _with_url(tmp_path, url_box, [HumanDecision(D.FIX_BY_HAND, actor="me"), touch_workflow])
    assert status is RunStatus.FAILED
    assert "protected: .gitea/workflows/x.yml" in _failed_summary(client)


def test_resume_rejects_symlink_out_of_repo(tmp_path: Path) -> None:
    url_box: list[str] = []

    def symlink(request: HumanRequest) -> HumanDecision:
        other = tmp_path / "human-link"
        run_git(["clone", "-q", "--branch", "agent/wi-1", url_box[0], str(other)], tmp_path)
        (other / "src" / "main" / "etc").symlink_to("/etc")
        run_git(["add", "-A"], other)
        run_git(["-c", "user.name=H", "-c", "user.email=h@x", "commit", "-q", "-m", "link"], other)
        run_git(["push", "-q", "origin", "agent/wi-1"], other)
        return HumanDecision(D.RESUME, actor="me")

    status, client = _with_url(tmp_path, url_box, [HumanDecision(D.FIX_BY_HAND, actor="me"), symlink])
    assert status is RunStatus.FAILED
    assert "symlink outside repository: src/main/etc" in _failed_summary(client)


def test_reentry_never_resets_behind_push(tmp_path: Path) -> None:
    url_box: list[str] = []
    human: dict[str, str] = {}
    recorder = Recorder()

    def resume(request: HumanRequest) -> HumanDecision:
        human["sha"] = _human_commit(tmp_path, url_box[0], "README.md", "# fixed by hand\n")
        return HumanDecision(D.RESUME, reentry_stage=Stage.BUILD, actor="me")

    changes = HumanDecision(D.REQUEST_CHANGES, reentry_stage=Stage.PLAN, comment="replan", actor="me")
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    url_box.append(url)
    client = RecordingClient(
        repository_url=url,
        autonomy="standard",
        decisions=[approve(), HumanDecision(D.FIX_BY_HAND, actor="me"), resume, changes, approve()],
    )
    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    heads: list[str] = []

    def plan(ctx: StageContext) -> StageReport:
        heads.append(ctx.workspace.head())
        return recorder.plan(ctx)

    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers={Stage.PLAN: plan, Stage.TESTS: recorder.tests, Stage.IMPLEMENT: Implementer(".sdlc/impl.txt")},
        gate_runner=ScriptedGates(STYLE_CAPPED),
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None, secret_files=()),
    )
    assert status is RunStatus.DONE, client.names("finish_run")
    assert _kinds(client) == [
        RequestKind.PLAN,
        RequestKind.ESCALATION,
        RequestKind.MANUAL_FIX,
        RequestKind.PRE_PR,
        RequestKind.PRE_PR,
    ]
    assert heads[-1] == human["sha"]  # the re-entered Plan starts from the pushed commit, not the run base
    remote = _remote(url)
    log = run_git(["--git-dir", remote, "log", "--format=%H", "main..agent/wi-1"], tmp_path).splitlines()
    assert human["sha"] in log and len(log) == 3  # bot push, human fix, final squash: history only grew


def test_escalation_abort(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, [HumanDecision(D.ABORT, actor="me")], gates=ScriptedGates(STYLE_CAPPED))
    assert status is RunStatus.CANCELLED
    assert client.names("finish_run") == []


def _with_url(
    tmp: Path, url_box: list[str], decisions: list[Any], *, gates: ScriptedGates | None = None
) -> tuple[RunStatus, RecordingClient]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    url_box.append(url)
    client = RecordingClient(repository_url=url, decisions=decisions, autonomy="autonomous")
    factory = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers={**Recorder().handlers(), Stage.IMPLEMENT: Implementer()},
        allowlists=ALLOWLISTS,
        gate_runner=gates or ScriptedGates(STYLE_CAPPED),
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None, secret_files=()),
    )
    return status, client


def test_retry_after_resume_does_not_hang(tmp_path: Path) -> None:
    """Gate stages commit nothing, so their checkpoint equals the previous one; the descent bookkeeping must not
    loop on it (review finding: infinite loop in _descends after fix_by_hand)."""
    from concurrent.futures import ThreadPoolExecutor

    url_box: list[str] = []

    def resume(request: HumanRequest) -> HumanDecision:
        _human_commit(tmp_path, url_box[0], "README.md", "# fixed by hand\n")
        return HumanDecision(D.RESUME, reentry_stage=Stage.IMPLEMENT, actor="me")

    decisions = [
        HumanDecision(D.FIX_BY_HAND, actor="me"),
        resume,
        HumanDecision(D.RETRY, reentry_stage=Stage.STYLE, actor="me"),
    ]
    gates = ScriptedGates({Stage.STYLE: [False] * 5})
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(_with_url, tmp_path, url_box, decisions, gates=gates)
        status, client = future.result(timeout=30)
    assert status is RunStatus.DONE, client.names("finish_run")
    assert _kinds(client) == [RequestKind.ESCALATION, RequestKind.MANUAL_FIX, RequestKind.ESCALATION]
