"""Plan and tests approvals with change requests (M6 design decisions 1–5)."""

import json
from pathlib import Path
from typing import Any

from sdlc_contract.client import StageReport
from sdlc_contract.human import Decision, HumanDecision, RequestKind, RequestStatus
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import StageContext, StageHandler, run_worker
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.gates.test_plan_gate import VALID
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

D = Decision
LOOP = HumanLoop(poll_s=0)


def approve() -> HumanDecision:
    return HumanDecision(D.APPROVE, actor="me")


class Recorder:
    """Handlers for PLAN and TESTS that write files under .sdlc/ and remember the contexts they saw."""

    def __init__(self, plans: list[dict[str, Any]] | None = None) -> None:
        self.contexts: list[StageContext] = []
        self.plans = plans or [VALID]

    def plan(self, ctx: StageContext) -> StageReport:
        self.contexts.append(ctx)
        runs = sum(1 for c in self.contexts if c.stage is Stage.PLAN)
        plan = self.plans[min(runs, len(self.plans)) - 1]
        path = ctx.workspace.root / ".sdlc" / "plan.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plan))
        return StageReport(stage=ctx.stage, passed=True)

    def tests(self, ctx: StageContext) -> StageReport:
        self.contexts.append(ctx)
        path = ctx.workspace.root / ".sdlc" / "tests.txt"
        path.write_text(f"tests attempt {ctx.attempt}\n")
        return StageReport(stage=ctx.stage, passed=True)

    def handlers(self) -> dict[Stage, StageHandler]:
        return {Stage.PLAN: self.plan, Stage.TESTS: self.tests}

    def ran(self, stage: Stage) -> list[StageContext]:
        return [c for c in self.contexts if c.stage is stage]


def _run(
    tmp: Path,
    decisions: list[HumanDecision | RequestStatus],
    *,
    recorder: Recorder | None = None,
    human: HumanLoop | None = LOOP,
    **job: Any,
) -> tuple[RunStatus, RecordingClient, Recorder, Path]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, decisions=decisions, **job)
    factory = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    recorder = recorder or Recorder()
    status = run_worker(1, client, workspace_factory=factory, handlers=recorder.handlers(), human=human)
    return status, client, recorder, tmp / "work" / "runs" / "1" / "repo"


def _kinds(client: RecordingClient) -> list[RequestKind]:
    return [r.kind for r in client.requests]


def _artifacts(client: RecordingClient) -> list[str]:
    return [args[1] for args in client.names("put_artifact")]


def _logs(client: RecordingClient) -> list[str]:
    return [args[3] for args in client.names("log")]


def test_supervised_asks_plan_and_tests(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, [approve(), approve()])
    assert status is RunStatus.DONE
    assert _kinds(client) == [RequestKind.PLAN, RequestKind.TESTS]
    plan_request, tests_request = client.requests
    assert plan_request.artifacts == (("plan.json", 1),)
    assert plan_request.options == (D.APPROVE, D.EDIT, D.REQUEST_CHANGES, D.REJECT)
    assert plan_request.summary.startswith("Plan: ")
    assert tests_request.artifacts == (("tests.diff", 1), ("changes.json", 1))
    assert tests_request.options == (D.APPROVE, D.REQUEST_CHANGES)
    assert tests_request.checkpoint_sha is not None
    assert client.names("finish_run") == [(1, RunStatus.DONE, None)]


def test_standard_asks_plan_only_before_pr(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, [approve()], autonomy="standard")
    assert status is RunStatus.DONE
    assert _kinds(client) == [RequestKind.PLAN]


def test_autonomous_asks_nothing(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, [], autonomy="autonomous")
    assert status is RunStatus.DONE
    assert client.names("request_human") == []


def test_approve_tests_option_adds_tests_request(tmp_path: Path) -> None:
    config = {"optional_gates": {"approve_tests": True}}
    status, client, _, _ = _run(tmp_path, [approve()], autonomy="autonomous", config=config)
    assert status is RunStatus.DONE
    assert _kinds(client) == [RequestKind.TESTS]


def test_approve_plan_off_skips_the_plan_request(tmp_path: Path) -> None:
    config = {"optional_gates": {"approve_plan": False}}
    status, client, _, _ = _run(tmp_path, [approve()], autonomy="supervised", config=config)
    assert status is RunStatus.DONE
    assert _kinds(client) == [RequestKind.TESTS]


def test_change_request_reenters_plan_and_reasks(tmp_path: Path) -> None:
    changes = HumanDecision(D.REQUEST_CHANGES, comment="split T-1", reentry_stage=Stage.PLAN, actor="me")
    recorder = Recorder(plans=[VALID, dict(VALID, title="Split plan")])
    status, client, recorder, _ = _run(tmp_path, [changes, approve(), approve()], recorder=recorder)
    assert status is RunStatus.DONE
    plans = recorder.ran(Stage.PLAN)
    assert len(plans) == 2
    assert plans[0].feedback is None
    assert plans[1].feedback is not None
    assert "## Change request (round 1)" in plans[1].feedback
    assert "split T-1" in plans[1].feedback
    assert "change-request-1.md" in _artifacts(client)
    assert _kinds(client) == [RequestKind.PLAN, RequestKind.PLAN, RequestKind.TESTS]
    assert client.requests[1].artifacts == (("plan.json", 2),)


def test_change_request_at_tests_keeps_plan_approval(tmp_path: Path) -> None:
    changes = HumanDecision(D.REQUEST_CHANGES, comment="more edge cases", reentry_stage=Stage.TESTS, actor="me")
    status, client, recorder, _ = _run(tmp_path, [approve(), changes, approve()])
    assert status is RunStatus.DONE
    assert len(recorder.ran(Stage.PLAN)) == 1
    tests = recorder.ran(Stage.TESTS)
    assert len(tests) == 2
    assert tests[1].feedback is not None and "more edge cases" in tests[1].feedback
    assert _kinds(client) == [RequestKind.PLAN, RequestKind.TESTS, RequestKind.TESTS]


def test_unchanged_plan_approval_still_valid(tmp_path: Path) -> None:
    """Re-entering Plan from the tests approval: the planner writes the same plan, so it is not asked again."""
    changes = HumanDecision(D.REQUEST_CHANGES, comment="rethink", reentry_stage=Stage.PLAN, actor="me")
    status, client, recorder, _ = _run(tmp_path, [approve(), changes, approve()])
    assert status is RunStatus.DONE
    assert len(recorder.ran(Stage.PLAN)) == 2
    assert _kinds(client) == [RequestKind.PLAN, RequestKind.TESTS, RequestKind.TESTS]
    assert "plan approval still valid" in _logs(client)


def test_edit_plan_commits_human_plan(tmp_path: Path) -> None:
    edited = dict(VALID, title="Edited by a human")
    edit = HumanDecision(D.EDIT, plan=edited, actor="me")
    status, client, recorder, repo = _run(tmp_path, [edit, approve()])
    assert status is RunStatus.DONE
    assert json.loads((repo / ".sdlc" / "plan.json").read_text()) == edited
    messages = run_git(["log", "--format=%s", "main..HEAD"], repo).splitlines()
    assert "sdlc: plan edited by me (run 1)" in messages
    assert messages[-2:] == ["sdlc: plan edited by me (run 1)", "sdlc: plan checkpoint (run 1)"]
    assert _artifacts(client).count("plan.json") == 2
    stored = [args[2] for args in client.names("put_artifact") if args[1] == "plan.json"][-1]
    assert json.loads(stored) == edited
    assert len(recorder.ran(Stage.PLAN)) == 1
    assert recorder.ran(Stage.TESTS)[0].workspace.root.joinpath(".sdlc/plan.json").read_text() == (
        json.dumps(edited, indent=2) + "\n"
    )


def test_reject_returns_cancelled_without_finish(tmp_path: Path) -> None:
    status, client, recorder, _ = _run(tmp_path, [HumanDecision(D.REJECT, comment="no", actor="me")])
    assert status is RunStatus.CANCELLED
    assert client.names("finish_run") == []
    assert recorder.ran(Stage.TESTS) == []


def test_expired_returns_parked_without_finish(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, [RequestStatus.EXPIRED])
    assert status is RunStatus.PARKED
    assert client.names("finish_run") == []


def test_change_rounds_cap_removes_option(tmp_path: Path) -> None:
    changes = HumanDecision(D.REQUEST_CHANGES, reentry_stage=Stage.PLAN, actor="me")
    recorder = Recorder(plans=[VALID, dict(VALID, title="v2")])
    config = {"retry_caps": {"change_rounds": 1}}
    status, client, _, _ = _run(tmp_path, [changes, approve(), approve()], recorder=recorder, config=config)
    assert status is RunStatus.DONE
    assert D.REQUEST_CHANGES in client.requests[0].options
    assert D.REQUEST_CHANGES not in client.requests[1].options


def test_no_human_loop_unchanged(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, [], human=None)
    assert status is RunStatus.DONE
    assert client.names("request_human") == []
