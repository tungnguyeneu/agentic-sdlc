import json
from pathlib import Path

import pytest

from sdlc_contract.client import StageReport
from sdlc_contract.states import Stage
from sdlc_worker.agent_stages import AgentStageDeps, make_agent_handlers
from sdlc_worker.agents.base import AgentResult, AgentUsage
from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.plan import PLAN_PATH
from sdlc_worker.pipeline import StageContext, StageOutcome
from sdlc_worker_java.pack import JavaPack
from tests.worker_core.gates.test_plan_gate import VALID
from tests.worker_core.worker.agent_fakes import FakeRunner
from tests.worker_core.worker.fakes import FakeWorkspace, RecordingClient


def _ctx(tmp_path: Path, stage: Stage, *, attempt: int = 1, feedback: str | None = None) -> StageContext:
    client = RecordingClient()
    workspace = FakeWorkspace(tmp_path / "repo")
    workspace.root.mkdir(parents=True, exist_ok=True)
    return StageContext(
        job=client.job, stage=stage, client=client, workspace=workspace, attempt=attempt, feedback=feedback
    )


class FakeRedGate:
    def __init__(self, *results: GateResult) -> None:
        self.results = list(results) or [GateResult(gate="red", passed=True, summary="red: ok")]
        self.events: list[str] = []

    def prepare(self, ctx: StageContext) -> None:
        self.events.append("prepare")

    def check(self, ctx: StageContext) -> GateResult:
        self.events.append("check")
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def _deps(runner: FakeRunner, red: FakeRedGate | None = None) -> AgentStageDeps:
    return AgentStageDeps(
        runner_factory=lambda ctx, prefix: runner,
        pack=JavaPack(),
        build_tool=lambda ctx: "gradle",
        red_gate=red or FakeRedGate(),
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
    assert _client(ctx).names("put_artifact") == []  # the pipeline stores the checkpointed plan
    assert json.loads((ctx.workspace.root / ".sdlc" / "plan.json").read_text()) == VALID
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


def test_tests_stage_runs_red_gate_and_retries(tmp_path: Path) -> None:
    failed = GateResult(gate="red", passed=False, summary="red: no new tests", feedback_md="## Red tests\n\nx\n")
    red = FakeRedGate(failed)
    order: list[str] = []
    runner = FakeRunner(script=lambda workdir: order.append("agent"))
    ctx = _ctx(tmp_path, Stage.TESTS)
    _write_plan(VALID)(ctx.workspace.root)  # type: ignore[operator]
    outcome = make_agent_handlers(_deps(runner, red))[Stage.TESTS](ctx)
    assert isinstance(outcome, StageOutcome)
    assert outcome.gate is failed and not outcome.report.passed
    assert outcome.report.summary == "red: no new tests" and outcome.report.input_tokens == 100
    assert red.events == ["prepare", "check"]
    profile, prompt = runner.calls[0]
    assert profile.role == "test_writer"
    assert profile.writable == JavaPack().allowlist(Stage.TESTS)
    assert profile.commands[0] == ("./gradlew",)
    assert '"Farewell"' in prompt
    assert JavaPack().stub_body in prompt
    assert "./gradlew --no-daemon --console=plain test" in prompt


def test_tests_stage_agent_failure_skips_red_check(tmp_path: Path) -> None:
    red = FakeRedGate()
    result = AgentResult("stuck", "", AgentUsage())
    outcome = make_agent_handlers(_deps(FakeRunner(result=result), red))[Stage.TESTS](_ctx(tmp_path, Stage.TESTS))
    assert isinstance(outcome, StageReport) and outcome.summary == "agent stopped: stuck"
    assert red.events == ["prepare"]


def _formatter_deps(runner: FakeRunner, calls: list[str], exit_code: int | None = 0) -> AgentStageDeps:
    from sdlc_worker.gates.process import CommandResult

    def formatter(ctx: StageContext, name: str) -> CommandResult:
        calls.append(name)
        return CommandResult(
            exit_code=exit_code, timed_out=exit_code is None, duration_s=0.1, output_tail="", log_path=Path("x")
        )

    return AgentStageDeps(
        runner_factory=lambda ctx, prefix: runner,
        pack=JavaPack(),
        build_tool=lambda ctx: "gradle",
        red_gate=FakeRedGate(),
        formatter=formatter,
    )


def _implement_ctx(tmp_path: Path, *, formatter: str = "none", feedback: str | None = None) -> StageContext:
    from dataclasses import replace

    from sdlc_contract.repo_config import load_repo_config

    ctx = _ctx(tmp_path, Stage.IMPLEMENT, feedback=feedback)
    _write_plan(VALID)(ctx.workspace.root)  # type: ignore[operator]
    return replace(ctx, repo_config=load_repo_config({"formatter": formatter}))


def test_implement_prompt_has_plan_and_feedback(tmp_path: Path) -> None:
    runner = FakeRunner()
    ctx = _implement_ctx(tmp_path, feedback="# Feedback 2\n\n## Coverage\n\n- lines 3, 4\n")
    report = make_agent_handlers(_deps(runner))[Stage.IMPLEMENT](ctx)
    assert isinstance(report, StageReport) and report.passed and report.input_tokens == 100
    profile, prompt = runner.calls[0]
    assert profile.role == "implementer"
    assert profile.writable == JavaPack().allowlist(Stage.IMPLEMENT)
    assert "src/test/**" in profile.protected
    assert "# Feedback 2" in prompt and '"Farewell"' in prompt
    assert "Do not edit tests" in prompt


def test_implement_runs_formatter_when_configured(tmp_path: Path) -> None:
    calls: list[str] = []
    ok = make_agent_handlers(_formatter_deps(FakeRunner(), calls))[Stage.IMPLEMENT](
        _implement_ctx(tmp_path, formatter="spotless")
    )
    assert isinstance(ok, StageReport) and ok.passed and calls == ["spotless"]
    failed = make_agent_handlers(_formatter_deps(FakeRunner(), calls, exit_code=1))[Stage.IMPLEMENT](
        _implement_ctx(tmp_path / "b", formatter="spotless")
    )
    assert isinstance(failed, StageReport)
    assert (failed.passed, failed.summary) == (False, "formatter failed (exit code 1)")
    timed_out = make_agent_handlers(_formatter_deps(FakeRunner(), calls, exit_code=None))[Stage.IMPLEMENT](
        _implement_ctx(tmp_path / "c", formatter="spotless")
    )
    assert isinstance(timed_out, StageReport) and timed_out.summary == "formatter timed out"


def test_implement_skips_formatter_by_default(tmp_path: Path) -> None:
    calls: list[str] = []
    make_agent_handlers(_formatter_deps(FakeRunner(), calls))[Stage.IMPLEMENT](_implement_ctx(tmp_path))
    assert calls == []


def test_make_formatter_runs_pack_command(tmp_path: Path) -> None:
    import stat

    from sdlc_worker.gating import make_formatter

    ctx = _implement_ctx(tmp_path, formatter="spotless")
    root = ctx.workspace.root
    (root / "build.gradle").write_text("plugins { id 'java' }\n")
    wrapper = root / "gradlew"
    wrapper.write_text('#!/bin/sh\necho "$@" > formatted.txt\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    result = make_formatter(JavaPack(), work_dir=tmp_path / "work", java_home=None)(ctx, "spotless")
    assert result.exit_code == 0
    assert (root / "formatted.txt").read_text() == "--no-daemon --console=plain spotlessApply\n"
    assert result.log_path == ctx.workspace.state_dir / "logs" / "formatter-1.log"


def test_tests_stage_formats_before_red_check(tmp_path: Path) -> None:
    """Spotless formats the whole project; formatting test sources at the end of Tests keeps Implement's run from
    touching src/test (protected there), which would fail the diff gate."""
    from dataclasses import replace

    from sdlc_contract.repo_config import load_repo_config

    calls: list[str] = []
    red = FakeRedGate()
    deps = _formatter_deps(FakeRunner(script=lambda workdir: calls.append("agent")), calls)
    deps = replace(deps, red_gate=red)
    ctx = replace(_ctx(tmp_path, Stage.TESTS), repo_config=load_repo_config({"formatter": "spotless"}))
    outcome = make_agent_handlers(deps)[Stage.TESTS](ctx)
    assert isinstance(outcome, StageOutcome) and outcome.report.passed
    assert calls == ["agent", "spotless"]
    assert red.events == ["prepare", "check"]
    failing = replace(_formatter_deps(FakeRunner(), [], exit_code=1), red_gate=FakeRedGate())
    report = make_agent_handlers(failing)[Stage.TESTS](
        replace(_ctx(tmp_path / "b", Stage.TESTS), repo_config=load_repo_config({"formatter": "spotless"}))
    )
    assert isinstance(report, StageReport) and report.summary == "formatter failed (exit code 1)"


REVIEW_OK = {
    "summary": "fine",
    "criteria": [{"id": "AC-1", "status": "met"}, {"id": "AC-2", "status": "met"}],
    "findings": [{"severity": "suggestion", "title": "rename"}],
}
REVIEW_BLOCKING = {**REVIEW_OK, "findings": [{"severity": "blocking", "file": "A.java", "line": 2, "title": "NPE"}]}


class ReviewRunner(FakeRunner):
    """Writes the scripted review (None: nothing) to the bound `review_output`, one entry per call."""

    def __init__(self, *reviews: object) -> None:
        super().__init__()
        self.reviews = list(reviews)

    def run(self, profile, prompt, workdir, on_event, session_id=None, inbox=None):  # type: ignore[no-untyped-def]
        result = super().run(profile, prompt, workdir, on_event, session_id, inbox)
        review = self.reviews.pop(0) if len(self.reviews) > 1 else self.reviews[0]
        if review is not None:
            assert profile.review_output is not None
            Path(profile.review_output).write_text(json.dumps(review))
        return result


def _review_ctx(tmp_path: Path, *, attempt: int = 1) -> StageContext:
    ctx = _ctx(tmp_path, Stage.REVIEW, attempt=attempt)
    (ctx.workspace.root / ".sdlc").mkdir()
    (ctx.workspace.root / PLAN_PATH).write_text(json.dumps(VALID))
    return ctx


def test_reviewer_profile_loads() -> None:
    from tests.worker_core.agents.test_profiles import load_profile

    profile = load_profile("review")
    assert profile.read_only and "submit_review" in profile.tools and "run_command" not in profile.tools
    assert "submit_review" in profile.system_text()


def test_review_prompt_contains_diff_and_criteria(tmp_path: Path) -> None:
    from sdlc_worker.agent_stages import review_prompt

    ctx = _review_ctx(tmp_path)
    prompt = review_prompt(ctx, _deps(FakeRunner()), "diff --git a/A.java b/A.java\n+x", False, ["AC-1", "AC-2"])
    assert "# Diff" in prompt and "+x" in prompt and "AC-1, AC-2" in prompt and "# Run base" in prompt
    assert "truncated" not in prompt
    assert "truncated" in review_prompt(ctx, _deps(FakeRunner()), "d", True, ["AC-1"])


def test_review_stage_passes(tmp_path: Path) -> None:
    runner = ReviewRunner(REVIEW_OK)
    ctx = _review_ctx(tmp_path)
    outcome = make_agent_handlers(_deps(runner))[Stage.REVIEW](ctx)
    assert isinstance(outcome, StageOutcome)
    assert outcome.report.passed and outcome.gate is not None and outcome.gate.passed
    assert outcome.report.summary == "review: 0 blocking, 1 suggestion(s); 2/2 criteria met"
    assert (outcome.report.input_tokens, outcome.report.output_tokens) == (100, 20)
    artifacts = {a[1]: a[2] for a in _client(ctx).names("put_artifact")}
    assert json.loads(artifacts["review-1.json"])["summary"] == "fine"


def test_review_stage_blocking_is_gate_verdict(tmp_path: Path) -> None:
    outcome = make_agent_handlers(_deps(ReviewRunner(REVIEW_BLOCKING)))[Stage.REVIEW](_review_ctx(tmp_path))
    assert isinstance(outcome, StageOutcome)
    assert outcome.gate is not None and not outcome.gate.passed and outcome.gate.gate == "review"
    assert not outcome.report.passed


def test_review_stage_retries_once_without_submission(tmp_path: Path) -> None:
    runner = ReviewRunner(None, REVIEW_OK)
    outcome = make_agent_handlers(_deps(runner))[Stage.REVIEW](_review_ctx(tmp_path))
    assert isinstance(outcome, StageOutcome) and outcome.report.passed
    assert len(runner.calls) == 2
    assert (outcome.report.input_tokens, outcome.report.output_tokens, outcome.report.cost_usd) == (200, 40, 1.0)


def test_review_stage_no_submission_fails(tmp_path: Path) -> None:
    runner = ReviewRunner(None)
    report = make_agent_handlers(_deps(runner))[Stage.REVIEW](_review_ctx(tmp_path))
    assert isinstance(report, StageReport)
    assert (report.passed, report.summary) == (False, "review: no review submitted")
    assert len(runner.calls) == 2


def test_review_profile_bound_read_only(tmp_path: Path) -> None:
    runner = ReviewRunner(REVIEW_OK)
    make_agent_handlers(_deps(runner))[Stage.REVIEW](_review_ctx(tmp_path, attempt=3))
    profile = runner.calls[0][0]
    assert profile.writable == () and profile.commands == ()
    assert profile.criteria_ids == ("AC-1", "AC-2")
    assert profile.review_output is not None and profile.review_output.endswith("review-3-1.json")
    assert not Path(profile.review_output).is_relative_to(tmp_path / "repo")


def test_review_stage_fails_closed_without_plan(tmp_path: Path) -> None:
    runner = ReviewRunner({"summary": "fine", "criteria": [], "findings": []})
    report = make_agent_handlers(_deps(runner))[Stage.REVIEW](_ctx(tmp_path, Stage.REVIEW))
    assert isinstance(report, StageReport)
    assert (report.passed, report.summary) == (False, "review: no valid plan to judge (plan: .sdlc/plan.json missing)")
    assert runner.calls == []


def test_implementer_profile_protects_plan(tmp_path: Path) -> None:
    runner = FakeRunner()
    make_agent_handlers(_deps(runner))[Stage.IMPLEMENT](_ctx(tmp_path, Stage.IMPLEMENT))
    assert PLAN_PATH in runner.calls[0][0].protected


def test_stage_returns_question(tmp_path: Path) -> None:
    def ask(workdir: Path) -> None:
        question = workdir.parent / "state" / "question-plan-1.json"
        question.parent.mkdir(parents=True, exist_ok=True)
        question.write_text(json.dumps({"question": "Which port?", "options": ["8080", "9090"]}))

    runner = FakeRunner(script=ask)  # type: ignore[arg-type]
    ctx = _ctx(tmp_path, Stage.PLAN)
    stale = ctx.workspace.state_dir / "question-plan-1.json"
    outcome = make_agent_handlers(_deps(runner))[Stage.PLAN](ctx)
    assert isinstance(outcome, StageOutcome)
    assert outcome.question is not None
    assert (outcome.question.question, outcome.question.options) == ("Which port?", ("8080", "9090"))
    assert not outcome.report.passed and outcome.report.summary == "needs input: Which port?"
    assert outcome.report.input_tokens == 100
    profile = runner.calls[0][0]
    assert profile.question_output == str(stale)
    # A file left over from an earlier run is removed before the agent starts.
    runner2 = FakeRunner(script=_write_plan(VALID))  # type: ignore[arg-type]
    outcome = make_agent_handlers(_deps(runner2))[Stage.PLAN](ctx)
    assert isinstance(outcome, StageOutcome) and outcome.question is None and outcome.report.passed


def test_agent_stage_passes_inbox(tmp_path: Path) -> None:
    import dataclasses

    from sdlc_worker.agents.base import InboxNote

    runner = FakeRunner(script=_write_plan(VALID))  # type: ignore[arg-type]

    def inbox() -> list[InboxNote]:
        return []

    ctx = dataclasses.replace(_ctx(tmp_path, Stage.PLAN), inbox=inbox)
    make_agent_handlers(_deps(runner))[Stage.PLAN](ctx)
    assert runner.inboxes == [inbox]


def test_review_prompt_carries_human_notes(tmp_path: Path) -> None:
    import dataclasses

    from sdlc_worker.agent_stages import review_prompt

    ctx = dataclasses.replace(_review_ctx(tmp_path), feedback="## Notes from humans\n\nuse UTC\n")
    prompt = review_prompt(ctx, _deps(FakeRunner()), "d", False, ["AC-1"])
    assert "## Notes from humans" in prompt and "use UTC" in prompt
    assert "# Feedback" not in review_prompt(_review_ctx(tmp_path / "b"), _deps(FakeRunner()), "d", False, ["AC-1"])


def test_prompts_show_earlier_jobs_only_when_there_are_some(tmp_path: Path) -> None:
    import dataclasses

    from sdlc_worker.agent_stages import implement_prompt, plan_prompt, tests_prompt

    deps = _deps(FakeRunner())
    ctx = _ctx(tmp_path, Stage.IMPLEMENT)
    assert "# Earlier jobs" not in implement_prompt(ctx, deps)
    job = dataclasses.replace(ctx.job, previous="## Job 1 (initial)\n\n- suggestion README.md:10: Docs missing.")
    ctx = dataclasses.replace(ctx, job=job)
    for prompt in (plan_prompt(ctx, deps), tests_prompt(ctx, deps), implement_prompt(ctx, deps)):
        assert "# Earlier jobs on this branch" in prompt and "README.md:10: Docs missing." in prompt


def test_plan_prompt_lists_the_paths_later_stages_may_change(tmp_path: Path) -> None:
    from sdlc_worker.agent_stages import plan_prompt

    prompt = plan_prompt(_ctx(tmp_path, Stage.PLAN), _deps(FakeRunner()))
    assert "# Paths each stage may change" in prompt
    assert "- tests: src/test/**, src/main/**" in prompt
    assert "- implement: src/main/**, build.gradle, build.gradle.kts, pom.xml, README.md, docs/**" in prompt


def test_prompt_hashes_are_logged(tmp_path: Path) -> None:
    runner = FakeRunner(script=_write_plan(VALID))  # type: ignore[arg-type]
    ctx = _ctx(tmp_path, Stage.PLAN)
    make_agent_handlers(_deps(runner))[Stage.PLAN](ctx)
    logs = [args[3] for name, args in ctx.client.calls if name == "log"]  # type: ignore[attr-defined]
    line = next(text for text in logs if text.startswith("prompt files: "))
    assert "common/plan/profile.yaml=" in line and "common/plan/system.md=" in line and "common/plan/task.md=" in line
    assert all(len(part.split("=")[1]) == 12 for part in line.removeprefix("prompt files: ").split(", "))
