import json
from pathlib import Path

import pytest

from app.agents.base import AgentResult, AgentUsage
from app.core.states import Stage
from app.gates.base import GateResult
from app.gates.plan import PLAN_PATH
from app.stacks.java import JavaPack
from app.worker.agent_stages import AgentStageDeps, make_agent_handlers
from app.worker.client import StageReport
from app.worker.pipeline import StageContext, StageOutcome
from tests.gates.test_plan_gate import VALID
from tests.worker.agent_fakes import FakeRunner
from tests.worker.fakes import FakeWorkspace, RecordingClient


def _ctx(tmp_path: Path, stage: Stage, *, attempt: int = 1, feedback: str | None = None) -> StageContext:
    client = RecordingClient()
    workspace = FakeWorkspace(tmp_path / "repo")
    workspace.root.mkdir(parents=True, exist_ok=True)
    return StageContext(
        job=client.job, stage=stage, client=client, workspace=workspace, attempt=attempt, feedback=feedback
    )


def _deps(runner: FakeRunner, red: GateResult | None = None) -> AgentStageDeps:
    return AgentStageDeps(
        runner_factory=lambda ctx, prefix: runner,
        pack=JavaPack(),
        build_tool=lambda ctx: "gradle",
        red_gate=lambda ctx: red or GateResult(gate="red", passed=True, summary="red: ok"),
    )


def _write_plan(plan: object) -> object:
    def script(workdir: Path) -> None:
        (workdir / ".sdlc").mkdir(exist_ok=True)
        (workdir / PLAN_PATH).write_text(json.dumps(plan))

    return script


def _client(ctx: StageContext) -> RecordingClient:
    assert isinstance(ctx.client, RecordingClient)
    return ctx.client


def test_plan_stage_success(tmp_path: Path) -> None:
    runner = FakeRunner(script=_write_plan(VALID))  # type: ignore[arg-type]
    ctx = _ctx(tmp_path, Stage.PLAN)
    outcome = make_agent_handlers(_deps(runner))[Stage.PLAN](ctx)
    assert isinstance(outcome, StageOutcome)
    assert outcome.report.passed and outcome.gate is not None and outcome.gate.passed
    assert (outcome.report.input_tokens, outcome.report.output_tokens, outcome.report.cost_usd) == (100, 20, 0.5)
    artifacts = {a[1]: a[2] for a in _client(ctx).names("put_artifact")}
    assert json.loads(artifacts["plan-1.json"]) == VALID
    prompt = runner.calls[0][1]
    assert "add x" in prompt and "plan.json" in prompt and "acceptance_criteria" in prompt
    logs = [a[3] for a in _client(ctx).names("log")]
    assert "agent action: file_editor create" in logs


def test_plan_stage_feedback_in_prompt(tmp_path: Path) -> None:
    runner = FakeRunner(script=_write_plan(VALID))  # type: ignore[arg-type]
    make_agent_handlers(_deps(runner))[Stage.PLAN](_ctx(tmp_path, Stage.PLAN, feedback="# Feedback 1\n\nfix ids"))
    assert "# Feedback 1" in runner.calls[0][1]


def test_plan_stage_invalid_plan_is_gate_verdict(tmp_path: Path) -> None:
    runner = FakeRunner(script=_write_plan({"title": "x"}))  # type: ignore[arg-type]
    ctx = _ctx(tmp_path, Stage.PLAN)
    outcome = make_agent_handlers(_deps(runner))[Stage.PLAN](ctx)
    assert isinstance(outcome, StageOutcome)
    assert outcome.gate is not None and not outcome.gate.passed and outcome.gate.gate == "plan"
    assert not outcome.report.passed
    assert _client(ctx).names("put_artifact") == []


def test_plan_stage_agent_error(tmp_path: Path) -> None:
    result = AgentResult("error", "", AgentUsage(5, 1, 0.0), error="RuntimeError: x")
    outcome = make_agent_handlers(_deps(FakeRunner(result=result)))[Stage.PLAN](_ctx(tmp_path, Stage.PLAN))
    assert isinstance(outcome, StageReport)
    assert (outcome.passed, outcome.summary) == (False, "agent stopped: error: RuntimeError: x")
    assert outcome.input_tokens == 5


@pytest.mark.parametrize("status", ["max_iterations", "stuck"])
def test_plan_stage_agent_stopped(tmp_path: Path, status: str) -> None:
    result = AgentResult(status, "", AgentUsage())  # type: ignore[arg-type]
    outcome = make_agent_handlers(_deps(FakeRunner(result=result)))[Stage.PLAN](_ctx(tmp_path, Stage.PLAN))
    assert isinstance(outcome, StageReport) and outcome.summary == f"agent stopped: {status}"


def test_plan_profile_bound_to_pack(tmp_path: Path) -> None:
    runner = FakeRunner(script=_write_plan(VALID))  # type: ignore[arg-type]
    make_agent_handlers(_deps(runner))[Stage.PLAN](_ctx(tmp_path, Stage.PLAN))
    profile = runner.calls[0][0]
    assert profile.role == "planner"
    assert profile.writable == JavaPack().allowlist(Stage.PLAN)
    assert profile.protected == JavaPack().protected(Stage.PLAN)
