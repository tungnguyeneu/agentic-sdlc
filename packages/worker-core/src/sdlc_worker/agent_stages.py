"""Agent stage handlers: Plan, Tests (red), Implement and Review (architecture §3, §4).

Each handler runs one agent session through an `AgentRunner`, then its own plain-code check. Prompts are built here
by code from the job, the plan file and the feedback; the agent never decides what runs next.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, TypedDict

from sdlc_contract.client import StageReport
from sdlc_contract.plan import PlanDoc
from sdlc_contract.states import Stage
from sdlc_worker.agents.base import AgentEvent, AgentResult, AgentRunner
from sdlc_worker.agents.review import ReviewDoc
from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.plan import PLAN_PATH, check_plan, plan_protected
from sdlc_worker.gates.process import CommandResult
from sdlc_worker.gates.review import review_verdict
from sdlc_worker.pipeline import AgentQuestion, StageContext, StageHandler, StageOutcome
from sdlc_worker.prompts import StepPrompts, default_common_dir, load_step
from sdlc_worker.stacks.base import StackPack

RunnerFactory = Callable[[StageContext, str], AgentRunner]
REVIEW_ATTEMPTS = 2  # a reviewer that finishes without submitting gets one fresh retry (M5 design decision 5)
MAX_REVIEW_DIFF_CHARS = 100_000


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
    prompts_dir: Path | None = None  # holds common/<step>/; None: the checkout's prompts/ (see sdlc_worker.prompts)

    def prompts(self, step: str, stack: str) -> StepPrompts:
        common = (self.prompts_dir / "common") if self.prompts_dir is not None else default_common_dir()
        return load_step(step, common, self.pack.prompts_dir(), stack_name=stack)


class _Usage(TypedDict):
    input_tokens: int
    output_tokens: int
    cost_usd: float


def question_path(ctx: StageContext) -> Path:
    """Where `ask_human` records the agent's question (state directory, outside the repository)."""
    return ctx.workspace.state_dir / f"question-{ctx.stage}-{ctx.attempt}.json"


def read_question(ctx: StageContext) -> AgentQuestion | None:
    path = question_path(ctx)
    try:
        raw = json.loads(path.read_text())
        question, options = raw["question"], raw.get("options", [])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(question, str) or not question.strip() or not isinstance(options, list):
        return None
    return AgentQuestion(question.strip(), tuple(str(o) for o in options))


def _asking(handler: StageHandler) -> StageHandler:
    """A stage whose agent may ask the human: its outcome carries the question (M6 design decision 12)."""

    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        result = handler(ctx)
        asked = read_question(ctx)
        if asked is None:
            return result
        report = result.report if isinstance(result, StageOutcome) else result
        return StageOutcome(replace(report, passed=False, summary=f"needs input: {asked.question}"), question=asked)

    return handle


def _usage(result: AgentResult) -> _Usage:
    return {
        "input_tokens": result.usage.input_tokens,
        "output_tokens": result.usage.output_tokens,
        "cost_usd": result.usage.cost_usd,
    }


def _run_agent(
    ctx: StageContext,
    deps: AgentStageDeps,
    step: str,
    prompt: str,
    *,
    review_output: Path | None = None,
    criteria_ids: Sequence[str] = (),
    log_prefix: str | None = None,
) -> tuple[AgentResult, StageReport]:
    """Runs the role's agent with the stage policy from the pack. The report is failed unless the agent finished."""
    prompts = deps.prompts(step, ctx.job.stack)
    ctx.client.log(ctx.job.run_id, ctx.stage, "info", f"prompt files: {prompts.hashes_line()}")
    profile = prompts.profile
    commands = deps.pack.agent_commands(deps.build_tool(ctx)) if "run_command" in profile.tools else ()
    question_output = None
    if "ask_human" in profile.tools:
        question_output = question_path(ctx)
        question_output.parent.mkdir(parents=True, exist_ok=True)
        question_output.unlink(missing_ok=True)  # only a question from this run counts
    profile = profile.bind(
        writable=deps.pack.allowlist(ctx.stage),
        protected=(*plan_protected(ctx.stage), *deps.pack.protected(ctx.stage)),
        commands=commands,
        review_output=str(review_output) if review_output is not None else None,
        criteria_ids=tuple(criteria_ids),
        question_output=str(question_output) if question_output is not None else None,
    )
    run_id, stage = ctx.job.run_id, ctx.stage

    def on_event(event: AgentEvent) -> None:
        ctx.client.log(run_id, stage, "info", f"agent {event.kind}: {event.text}")

    runner = deps.runner_factory(ctx, log_prefix or f"{stage}-{ctx.attempt}")
    result = runner.run(profile, prompt, ctx.workspace.root, on_event, inbox=ctx.inbox)
    asked = read_question(ctx) if question_output is not None else None
    if asked is not None:  # the agent stopped to ask: no checks run on a half-done stage
        return result, StageReport(
            stage=stage, passed=False, summary=f"needs input: {asked.question}", **_usage(result)
        )
    if result.status != "finished":
        summary = f"agent stopped: {result.status}" + (f": {result.error}" if result.error else "")
        return result, StageReport(stage=stage, passed=False, summary=summary, **_usage(result))
    return result, StageReport(stage=stage, passed=True, summary=result.final_message[:500] or None, **_usage(result))


def _feedback_section(ctx: StageContext) -> str:
    return f"\n# Feedback\n\n{ctx.feedback}\n" if ctx.feedback else ""


def _previous_section(ctx: StageContext) -> str:
    """A follow-up job's earlier jobs: what they asked for, their PR text and their review findings."""
    return f"\n# Earlier jobs on this branch\n\n{ctx.job.previous}\n" if ctx.job.previous else ""


def _paths_section(deps: AgentStageDeps) -> str:
    """The paths the later agent stages may change: a plan task outside them cannot be done."""
    lines = []
    for stage in (Stage.TESTS, Stage.IMPLEMENT):
        paths = [p for p in deps.pack.allowlist(stage) if not p.startswith(".sdlc/")]
        lines.append(f"- {stage.value}: {', '.join(paths)}\n")
    return (
        "\n# Paths each stage may change\n\n"
        + "".join(lines)
        + "\nPlan only tasks those stages can do within these paths. Name anything else in the summary as out of "
        "scope.\n"
    )


def plan_prompt(ctx: StageContext, deps: AgentStageDeps) -> str:
    return deps.prompts("plan", ctx.job.stack).render(
        request=ctx.job.request_text,
        plan_path=PLAN_PATH,
        plan_schema=json.dumps(PlanDoc.model_json_schema(), indent=2),
        paths=_paths_section(deps),
        previous=_previous_section(ctx),
        feedback=_feedback_section(ctx),
    )


def _plan_stage(deps: AgentStageDeps) -> StageHandler:
    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        result, report = _run_agent(ctx, deps, "plan", plan_prompt(ctx, deps))
        if not report.passed:
            return report
        gate, _doc = check_plan(ctx.workspace.root)
        report = StageReport(stage=ctx.stage, passed=gate.passed, summary=gate.summary, **_usage(result))
        return StageOutcome(report, gate)  # the pipeline stores the checkpointed plan as `plan.json`

    return handle


def _plan_text(ctx: StageContext) -> str:
    path = ctx.workspace.root / PLAN_PATH
    return path.read_text() if path.is_file() and not path.is_symlink() else "(no plan file)"


def tests_prompt(ctx: StageContext, deps: AgentStageDeps) -> str:
    return deps.prompts("tests", ctx.job.stack).render(
        request=ctx.job.request_text,
        plan_path=PLAN_PATH,
        plan=_plan_text(ctx),
        stub_body=deps.pack.stub_body,
        build=" ".join(deps.pack.gate("build", deps.build_tool(ctx)).argv),
        previous=_previous_section(ctx),
        feedback=_feedback_section(ctx),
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
        result, report = _run_agent(ctx, deps, "tests", tests_prompt(ctx, deps))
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
    return deps.prompts("implement", ctx.job.stack).render(
        request=ctx.job.request_text,
        plan_path=PLAN_PATH,
        plan=_plan_text(ctx),
        build=" ".join(deps.pack.gate("build", deps.build_tool(ctx)).argv),
        previous=_previous_section(ctx),
        feedback=_feedback_section(ctx),
    )


def _implement_stage(deps: AgentStageDeps) -> StageHandler:
    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        result, report = _run_agent(ctx, deps, "implement", implement_prompt(ctx, deps))
        if not report.passed:
            return report
        return _format(ctx, deps, result) or report

    return handle


def _fence(text: str, info: str = "") -> str:
    """A fenced block whose fence is longer than any backtick run inside `text`."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{text}\n{fence}\n"


def review_prompt(
    ctx: StageContext, deps: AgentStageDeps, diff: str, truncated: bool, criteria_ids: Sequence[str]
) -> str:
    changed = "".join(f"- {c.path} ({c.status})\n" for c in ctx.workspace.changed_paths(ctx.base_sha)) or "(none)\n"
    note = (
        f"\nThe diff is truncated at {MAX_REVIEW_DIFF_CHARS} characters; read the changed files for the rest.\n"
        if truncated
        else ""
    )
    return deps.prompts("review", ctx.job.stack).render(
        request=ctx.job.request_text,
        plan_path=PLAN_PATH,
        plan_block=_fence(_plan_text(ctx), "json"),
        run_base=ctx.base_sha,
        changed=changed,
        diff_block=_fence(diff, "diff"),
        truncated_note=note,
        criteria=", ".join(criteria_ids) or "(none: submit an empty criteria list)",
        previous=_previous_section(ctx),
        feedback=_feedback_section(ctx),
    )


def _read_review(path: Path) -> ReviewDoc | None:
    if not path.is_file():
        return None
    try:
        return ReviewDoc.model_validate_json(path.read_text())
    except ValueError:
        return None


def _review_stage(deps: AgentStageDeps) -> StageHandler:
    def handle(ctx: StageContext) -> StageReport | StageOutcome:
        plan_gate, plan = check_plan(ctx.workspace.root)
        if plan is None:  # fail closed: without the plan there are no criteria to judge
            return StageReport(
                stage=ctx.stage, passed=False, summary=f"review: no valid plan to judge ({plan_gate.summary})"
            )
        criteria_ids = [c.id for c in plan.acceptance_criteria]
        diff, truncated = ctx.workspace.diff_text(ctx.base_sha, max_chars=MAX_REVIEW_DIFF_CHARS)
        prompt = review_prompt(ctx, deps, diff, truncated, criteria_ids)
        usage: _Usage = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
        for i in range(1, REVIEW_ATTEMPTS + 1):
            output = ctx.workspace.state_dir / f"review-{ctx.attempt}-{i}.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.unlink(missing_ok=True)
            result, report = _run_agent(
                ctx,
                deps,
                "review",
                prompt,
                review_output=output,
                criteria_ids=criteria_ids,
                log_prefix=f"{ctx.stage}-{ctx.attempt}-{i}",
            )
            for key, value in _usage(result).items():
                usage[key] += value  # type: ignore[literal-required]
            if not report.passed:
                return StageReport(stage=ctx.stage, passed=False, summary=report.summary, **usage)
            doc = _read_review(output)
            if doc is None:
                ctx.client.log(ctx.job.run_id, ctx.stage, "warning", f"review attempt {i}: no review submitted")
                continue
            ctx.client.put_artifact(ctx.job.run_id, f"review-{ctx.attempt}.json", doc.model_dump_json().encode())
            gate = review_verdict(doc)
            return StageOutcome(StageReport(stage=ctx.stage, passed=gate.passed, summary=gate.summary, **usage), gate)
        return StageReport(stage=ctx.stage, passed=False, summary="review: no review submitted", **usage)

    return handle


def make_agent_handlers(deps: AgentStageDeps) -> dict[Stage, StageHandler]:
    return {
        Stage.PLAN: _asking(_plan_stage(deps)),
        Stage.TESTS: _asking(_tests_stage(deps)),
        Stage.IMPLEMENT: _asking(_implement_stage(deps)),
        Stage.REVIEW: _review_stage(deps),
    }
