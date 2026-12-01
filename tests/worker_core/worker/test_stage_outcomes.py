"""Agent-stage verdicts (M4): Plan and Tests checks retry their own stage; usage is reported and budgeted."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.gates.base import GateResult
from sdlc_worker.pipeline import StageContext, StageOutcome, run_worker
from sdlc_worker.workspace.base import Workspace
from tests.worker_core.worker.fakes import FakeWorkspace, RecordingClient


@pytest.fixture
def workspace(tmp_path: Path) -> FakeWorkspace:
    return FakeWorkspace(tmp_path / "repo")


@pytest.fixture
def factory(workspace: FakeWorkspace) -> Callable[[JobSpec], Workspace]:
    return lambda job: workspace


def _failing_then_passing(
    stage: Stage, failures: int, seen: list[str | None] | None = None
) -> Callable[[StageContext], StageOutcome]:
    calls = {"n": 0}

    def handler(ctx: StageContext) -> StageOutcome:
        calls["n"] += 1
        if seen is not None:
            seen.append(ctx.feedback)
        if calls["n"] <= failures:
            summary = f"{stage}: bad"
            gate = GateResult(gate=stage.value, passed=False, summary=summary, feedback_md=f"## {stage}\n\n- x\n")
            return StageOutcome(StageReport(stage=stage, passed=False, summary=summary), gate)
        passed = GateResult(gate=stage.value, passed=True, summary="ok")
        return StageOutcome(StageReport(stage=stage, passed=True), passed)

    return handler


def _started(client: RecordingClient) -> list[Stage]:
    return [a[1] for a in client.names("stage_started")]


def test_plan_check_failure_retries_plan(factory: Callable[[JobSpec], Workspace]) -> None:
    seen: list[str | None] = []
    client = RecordingClient()
    handlers = {Stage.PLAN: _failing_then_passing(Stage.PLAN, 1, seen)}
    assert run_worker(1, client, workspace_factory=factory, handlers=handlers) is RunStatus.DONE
    assert _started(client)[:3] == [Stage.PLAN, Stage.PLAN, Stage.TESTS]
    assert seen[0] is None
    assert seen[1] is not None and seen[1].startswith("# Feedback 1")
    assert [a[1] for a in client.names("put_artifact")] == ["feedback-1.md"]


def test_tests_check_failure_retries_tests(factory: Callable[[JobSpec], Workspace]) -> None:
    implement_feedback: list[str | None] = []

    def implement(ctx: StageContext) -> StageReport:
        implement_feedback.append(ctx.feedback)
        return StageReport(stage=ctx.stage, passed=True)

    client = RecordingClient()
    handlers = {Stage.TESTS: _failing_then_passing(Stage.TESTS, 1), Stage.IMPLEMENT: implement}
    assert run_worker(1, client, workspace_factory=factory, handlers=handlers) is RunStatus.DONE
    assert _started(client)[:4] == [Stage.PLAN, Stage.TESTS, Stage.TESTS, Stage.IMPLEMENT]
    assert implement_feedback == [None]


def test_plan_cap_escalates(factory: Callable[[JobSpec], Workspace]) -> None:
    client = RecordingClient(config={"retry_caps": {"plan": 1}})
    handlers = {Stage.PLAN: _failing_then_passing(Stage.PLAN, 99)}
    assert run_worker(1, client, workspace_factory=factory, handlers=handlers) is RunStatus.ESCALATED
    assert _started(client) == [Stage.PLAN, Stage.PLAN]
    assert client.calls[-1] == ("finish_run", (1, RunStatus.ESCALATED, "plan: bad"))


def test_agent_failure_fails_run(factory: Callable[[JobSpec], Workspace], workspace: FakeWorkspace) -> None:
    def implement(ctx: StageContext) -> StageReport:
        return StageReport(stage=ctx.stage, passed=False, summary="agent stopped: max_iterations")

    client = RecordingClient()
    assert run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: implement}) is RunStatus.FAILED
    assert client.calls[-1] == ("finish_run", (1, RunStatus.FAILED, "agent stopped: max_iterations"))
    assert workspace.resets
    assert client.names("put_artifact") == []


def test_usage_reported_and_budget_escalates(factory: Callable[[JobSpec], Workspace]) -> None:
    def plan(ctx: StageContext) -> StageReport:
        return StageReport(stage=ctx.stage, passed=True, input_tokens=60, output_tokens=50, cost_usd=0.01)

    client = RecordingClient(config={"budgets": {"max_tokens": 100}})
    assert run_worker(1, client, workspace_factory=factory, handlers={Stage.PLAN: plan}) is RunStatus.ESCALATED
    report = client.names("stage_finished")[0][1]
    assert (report.input_tokens, report.output_tokens, report.cost_usd) == (60, 50, 0.01)
    assert report.passed and report.checkpoint_sha is not None
    assert client.calls[-1] == ("finish_run", (1, RunStatus.ESCALATED, "token budget exceeded: 110 > 100"))


def test_feedback_cleared_after_pass(factory: Callable[[JobSpec], Workspace]) -> None:
    from tests.worker_core.worker.test_gate_loop import ScriptedGates

    implement_feedback: list[str | None] = []

    def implement(ctx: StageContext) -> StageReport:
        implement_feedback.append(ctx.feedback)
        return StageReport(stage=ctx.stage, passed=True)

    client = RecordingClient()
    gates = ScriptedGates({Stage.BUILD: [False, True], Stage.STYLE: [False]})
    run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: implement}, gate_runner=gates)
    assert implement_feedback[0] is None
    assert implement_feedback[1] is not None and implement_feedback[1].startswith("# Feedback 1")
    assert implement_feedback[2] is not None and implement_feedback[2].startswith("# Feedback 2")
    assert len(implement_feedback) == 3


def test_handler_wins_over_gate_runner(factory: Callable[[JobSpec], Workspace]) -> None:
    ran: list[str] = []

    def gate_runner(stage: Stage, ctx: StageContext) -> GateResult:
        ran.append(f"gate:{stage}")
        return GateResult(gate=stage.value, passed=True, summary="ok")

    def review(ctx: StageContext) -> StageOutcome:
        ran.append("handler:review")
        return StageOutcome(StageReport(stage=Stage.REVIEW, passed=True), GateResult("review", True, "ok"))

    client = RecordingClient()
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.REVIEW: review}, gate_runner=gate_runner)
    assert status is RunStatus.DONE
    assert "handler:review" in ran and "gate:review" not in ran and "gate:build" in ran


def test_review_failure_routes_to_implement(factory: Callable[[JobSpec], Workspace]) -> None:
    seen: list[str | None] = []
    client = RecordingClient()

    def implement(ctx: StageContext) -> StageReport:
        seen.append(ctx.feedback)
        return StageReport(stage=Stage.IMPLEMENT, passed=True)

    handlers = {Stage.REVIEW: _failing_then_passing(Stage.REVIEW, 1), Stage.IMPLEMENT: implement}
    assert run_worker(1, client, workspace_factory=factory, handlers=handlers) is RunStatus.DONE
    started = _started(client)
    assert started[started.index(Stage.REVIEW) + 1] is Stage.IMPLEMENT
    assert seen[0] is None and seen[1] is not None and "## review" in seen[1]


def _build_fails_once(stage_to_fail: Stage = Stage.BUILD) -> Callable[[Stage, StageContext], GateResult]:
    calls = {"n": 0}

    def gate_runner(stage: Stage, ctx: StageContext) -> GateResult:
        if stage is stage_to_fail:
            calls["n"] += 1
            if calls["n"] == 1:
                return GateResult(
                    gate=stage.value, passed=False, summary="tests: 3 run, 1 failed", feedback_md="## B\n"
                )
        return GateResult(gate=stage.value, passed=True, summary="ok")

    return gate_runner


def _triage(category: str | None, calls: list[Stage] | None = None) -> Any:
    from sdlc_worker.agents.base import AgentUsage
    from sdlc_worker.agents.triage import Triage

    def triage(ctx: StageContext, gate: GateResult) -> tuple[Any, AgentUsage]:
        if calls is not None:
            calls.append(ctx.stage)
        if category == "raise":
            raise RuntimeError("provider down")
        found = None if category is None else Triage(category=category, reason="because")  # type: ignore[arg-type]
        return found, AgentUsage(10, 5, 0.01)

    return triage


TRIAGE_ON = {"optional_gates": {"triage": True}}


def test_triage_impl_bug_retries_with_reason(factory: Callable[[JobSpec], Workspace]) -> None:
    seen: list[str | None] = []
    client = RecordingClient(config=TRIAGE_ON)

    def implement(ctx: StageContext) -> StageReport:
        seen.append(ctx.feedback)
        return StageReport(stage=Stage.IMPLEMENT, passed=True)

    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers={Stage.IMPLEMENT: implement},
        gate_runner=_build_fails_once(),
        triage=_triage("impl_bug"),
    )
    assert status is RunStatus.DONE
    assert seen[1] is not None and "## Triage\n\nimpl_bug: because" in seen[1]
    build = [a[1] for a in client.names("stage_finished") if a[1].stage is Stage.BUILD][0]
    assert (build.input_tokens, build.output_tokens, build.cost_usd) == (10, 5, 0.01)


def test_triage_test_bug_escalates(factory: Callable[[JobSpec], Workspace]) -> None:
    client = RecordingClient(config=TRIAGE_ON)
    status = run_worker(
        1, client, workspace_factory=factory, gate_runner=_build_fails_once(), triage=_triage("test_bug")
    )
    assert status is RunStatus.ESCALATED
    assert client.calls[-1] == ("finish_run", (1, RunStatus.ESCALATED, "triage: test_bug: because"))
    assert "feedback-1.md" in [a[1] for a in client.names("put_artifact")]


def test_triage_off_by_default(factory: Callable[[JobSpec], Workspace]) -> None:
    calls: list[Stage] = []
    status = run_worker(
        1,
        RecordingClient(),
        workspace_factory=factory,
        gate_runner=_build_fails_once(),
        triage=_triage("test_bug", calls),
    )
    assert status is RunStatus.DONE and calls == []


def test_triage_only_for_build(factory: Callable[[JobSpec], Workspace]) -> None:
    calls: list[Stage] = []
    client = RecordingClient(config=TRIAGE_ON)
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        gate_runner=_build_fails_once(Stage.STYLE),
        triage=_triage("test_bug", calls),
    )
    assert status is RunStatus.DONE and calls == []


def test_triage_exception_routes_normally(factory: Callable[[JobSpec], Workspace]) -> None:
    client = RecordingClient(config=TRIAGE_ON)
    status = run_worker(1, client, workspace_factory=factory, gate_runner=_build_fails_once(), triage=_triage("raise"))
    assert status is RunStatus.DONE
    assert any("triage failed: RuntimeError: provider down" in a[3] for a in client.names("log"))
