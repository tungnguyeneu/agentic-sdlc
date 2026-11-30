"""Agent stage handlers: Plan, Tests (red) and Implement (architecture §3, §4).

Each handler runs one agent session through an `AgentRunner`, then its own plain-code check. Prompts are built here
by code from the job, the plan file and the feedback; the agent never decides what runs next.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypedDict

from app.agents.base import AgentEvent, AgentResult, AgentRunner
from app.agents.plan import PlanDoc
from app.agents.profiles import load_profile
from app.core.states import Stage
from app.gates.base import GateResult
from app.gates.plan import PLAN_PATH, check_plan
from app.gates.process import CommandResult
from app.stacks.base import StackPack
from app.worker.client import StageReport
from app.worker.pipeline import StageContext, StageHandler, StageOutcome

RunnerFactory = Callable[[StageContext, str], AgentRunner]


class RedGate(Protocol):
    def prepare(self, ctx: StageContext) -> None:
        """Record the baseline test outcomes on the current checkpoint, before the test writer runs."""
        ...

    def check(self, ctx: StageContext) -> GateResult:
        """Run the tests again and judge the new ones against the baseline."""
        ...


@dataclass(frozen=True)
class AgentStageDeps:
    runner_factory: RunnerFactory  # (context, log prefix such as "plan-1") -> runner
    pack: StackPack
    build_tool: Callable[[StageContext], str]
    red_gate: RedGate
    formatter: Callable[[StageContext, str], CommandResult] | None = None


class _Usage(TypedDict):
    input_tokens: int
    output_tokens: int
    cost_usd: float


def _usage(result: AgentResult) -> _Usage:
    return {
        "input_tokens": result.usage.input_tokens,
        "output_tokens": result.usage.output_tokens,
        "cost_usd": result.usage.cost_usd,
    }


def _run_agent(ctx: StageContext, deps: AgentStageDeps, role: str, prompt: str) -> tuple[AgentResult, StageReport]:
    """Runs the role's agent with the stage policy from the pack. The report is failed unless the agent finished."""
    profile = load_profile(role)
    commands = deps.pack.agent_commands(deps.build_tool(ctx)) if "run_command" in profile.tools else ()
    profile = profile.bind(
        writable=deps.pack.allowlist(ctx.stage), protected=deps.pack.protected(ctx.stage), commands=commands
    )
    run_id, stage = ctx.job.run_id, ctx.stage

    def on_event(event: AgentEvent) -> None:
        ctx.client.log(run_id, stage, "info", f"agent {event.kind}: {event.text}")

    runner = deps.runner_factory(ctx, f"{stage}-{ctx.attempt}")
    result = runner.run(profile, prompt, ctx.workspace.root, on_event)
    if result.status != "finished":
        summary = f"agent stopped: {result.status}" + (f": {result.error}" if result.error else "")
        return result, StageReport(stage=stage, passed=False, summary=summary, **_usage(result))
    return result, StageReport(stage=stage, passed=True, summary=result.final_message[:500] or None, **_usage(result))


def _feedback_section(ctx: StageContext) -> str:
    return f"\n# Feedback\n\n{ctx.feedback}\n" if ctx.feedback else ""


def plan_prompt(ctx: StageContext) -> str:
    schema = json.dumps(PlanDoc.model_json_schema(), indent=2)
    return (
        f"# Request\n\n{ctx.job.request_text}\n\n"
        f"# Output\n\nWrite {PLAN_PATH} with this JSON schema, then call finish.\n\n```json\n{schema}\n```\n"
        f"{_feedback_section(ctx)}"
    )


def _plan_stage(deps: AgentStageDeps) -> StageHandler:
    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        result, report = _run_agent(ctx, deps, "planner", plan_prompt(ctx))
        if not report.passed:
            return report
        gate, _doc = check_plan(ctx.workspace.root)
        report = StageReport(stage=ctx.stage, passed=gate.passed, summary=gate.summary, **_usage(result))
        if gate.passed:
            content = (ctx.workspace.root / PLAN_PATH).read_bytes()
            ctx.client.put_artifact(ctx.job.run_id, f"plan-{ctx.attempt}.json", content)
        return StageOutcome(report, gate)

    return handle


def _plan_text(ctx: StageContext) -> str:
    path = ctx.workspace.root / PLAN_PATH
    return path.read_text() if path.is_file() and not path.is_symlink() else "(no plan file)"


def tests_prompt(ctx: StageContext, deps: AgentStageDeps) -> str:
    build = " ".join(deps.pack.gate("build", deps.build_tool(ctx)).argv)
    return (
        f"# Request\n\n{ctx.job.request_text}\n\n"
        f"# Plan ({PLAN_PATH})\n\n```json\n{_plan_text(ctx)}\n```\n\n"
        f"# Stub body\n\n`{deps.pack.stub_body}`\n\n"
        f"# Build command\n\n`{build}`\n"
        f"{_feedback_section(ctx)}"
    )


def _format(ctx: StageContext, deps: AgentStageDeps, result: AgentResult) -> StageReport | None:
    """Runs the configured formatter (code, not agent); a failed report, or None when it passed or none is set.

    It runs at the end of Tests as well as Implement: formatters such as Spotless format the whole project, so test
    sources must already be formatted when Implement (which may not touch them) runs it."""
    if ctx.repo_config.formatter == "none":
        return None
    if deps.formatter is None:
        raise ValueError(f"formatter {ctx.repo_config.formatter!r} configured but this worker has no formatter")
    command = deps.formatter(ctx, ctx.repo_config.formatter)
    if command.timed_out:
        return StageReport(stage=ctx.stage, passed=False, summary="formatter timed out", **_usage(result))
    if command.exit_code != 0:
        summary = f"formatter failed (exit code {command.exit_code})"
        return StageReport(stage=ctx.stage, passed=False, summary=summary, **_usage(result))
    return None


def _tests_stage(deps: AgentStageDeps) -> StageHandler:
    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        deps.red_gate.prepare(ctx)
        result, report = _run_agent(ctx, deps, "test_writer", tests_prompt(ctx, deps))
        if not report.passed:
            return report
        formatted = _format(ctx, deps, result)
        if formatted is not None:
            return formatted
        gate = deps.red_gate.check(ctx)
        return StageOutcome(
            StageReport(stage=ctx.stage, passed=gate.passed, summary=gate.summary, **_usage(result)), gate
        )

    return handle


def implement_prompt(ctx: StageContext, deps: AgentStageDeps) -> str:
    build = " ".join(deps.pack.gate("build", deps.build_tool(ctx)).argv)
    return (
        f"# Request\n\n{ctx.job.request_text}\n\n"
        f"# Plan ({PLAN_PATH})\n\n```json\n{_plan_text(ctx)}\n```\n\n"
        f"# Build command\n\n`{build}`\n\n"
        "# Rules\n\nDo not edit tests. Make the failing tests pass by implementing the stubs and the plan.\n"
        f"{_feedback_section(ctx)}"
    )


def _implement_stage(deps: AgentStageDeps) -> StageHandler:
    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        result, report = _run_agent(ctx, deps, "implementer", implement_prompt(ctx, deps))
        if not report.passed:
            return report
        return _format(ctx, deps, result) or report

    return handle


def make_agent_handlers(deps: AgentStageDeps) -> dict[Stage, StageHandler]:
    return {Stage.PLAN: _plan_stage(deps), Stage.TESTS: _tests_stage(deps), Stage.IMPLEMENT: _implement_stage(deps)}
