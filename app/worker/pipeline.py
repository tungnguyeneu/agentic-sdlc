"""Worker pipeline: runs the stages of one run in order (architecture §3, §5, §11).

Setup clones the repository and creates the run branch. After every stage, worker code stages the changes, runs the
diff gate against the last checkpoint and commits a checkpoint. Stage order is deterministic code, never an LLM.

A stage's handler runs when there is one; otherwise gate stages (build, style, coverage, review, sonar) run through a
`GateRunner` when one is given. Agent stages (Plan, Tests, Implement, Review) run through handlers, which may return a
`StageOutcome` carrying their own check (plan schema, red gate, review verdict). A failed check writes
`feedback-<N>.md` as a run artifact and retries its target stage (`RETRY_TARGET`: Plan and Tests retry themselves,
gates and Review go back to Implement); a per-check retry cap or the global budget ends the run in ESCALATED, and so
does the token budget. Without handlers or a gate runner, stages are dummies (the M2 behaviour).
"""

import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from app.agents.base import AgentUsage
from app.agents.triage import Triage
from app.core.repo_config import RepoConfig, load_repo_config
from app.core.states import RunStatus, Stage, stages_from
from app.gates.base import GateResult
from app.gates.diff import check_diff
from app.gates.feedback import render_feedback
from app.gates.plan import plan_protected
from app.stacks.base import StackPack
from app.worker.client import ControlPlaneClient, JobSpec, StageReport
from app.workspace.base import Workspace

DEFAULT_ALLOWED: tuple[str, ...] = (".sdlc/**",)
HEARTBEAT_INTERVAL_S = 30.0  # well under the control plane's heartbeat timeout (300 s by default)
GATE_STAGES: tuple[Stage, ...] = (Stage.BUILD, Stage.STYLE, Stage.COVERAGE, Stage.REVIEW, Stage.SONAR)
RETRY_TARGET: Mapping[Stage, Stage] = {
    Stage.PLAN: Stage.PLAN,
    Stage.TESTS: Stage.TESTS,
    **{gate: Stage.IMPLEMENT for gate in GATE_STAGES},
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StageContext:
    job: JobSpec
    stage: Stage
    client: ControlPlaneClient
    workspace: Workspace
    repo_config: RepoConfig = field(default_factory=RepoConfig)
    base_sha: str = ""  # the run base: the base-branch commit cloned at setup
    attempt: int = 1  # attempt number of this stage in this run
    feedback: str | None = None  # the latest feedback-N.md text addressed to this stage


@dataclass(frozen=True)
class StageOutcome:
    """A handler's report plus the verdict of its own check; a failed `gate` is retried like a gate failure."""

    report: StageReport
    gate: GateResult | None = None


StageHandler = Callable[[StageContext], StageReport | StageOutcome]
WorkspaceFactory = Callable[[JobSpec], Workspace]
GateRunner = Callable[[Stage, StageContext], GateResult]
TriageFn = Callable[[StageContext, GateResult], tuple[Triage | None, AgentUsage]]


def dummy_stage(ctx: StageContext) -> StageReport:
    ctx.client.log(ctx.job.run_id, ctx.stage, "info", f"dummy stage {ctx.stage}")
    path = ctx.workspace.root / ".sdlc" / "dummy" / f"{ctx.stage}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"dummy {ctx.stage}\n")
    return StageReport(stage=ctx.stage, passed=True)


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


@dataclass(frozen=True)
class _Paths:
    allowlists: Mapping[Stage, Sequence[str]]
    protected: Sequence[str]
    pack: StackPack | None

    def allowed(self, stage: Stage) -> Sequence[str]:
        if stage in self.allowlists:
            return self.allowlists[stage]
        return self.pack.allowlist(stage) if self.pack else DEFAULT_ALLOWED

    def protected_for(self, stage: Stage) -> Sequence[str]:
        return (*self.protected, *plan_protected(stage), *(self.pack.protected(stage) if self.pack else ()))

    @property
    def ignorable(self) -> Sequence[str]:
        return self.pack.ignorable if self.pack else ()


def _checkpoint(ws: Workspace, run_id: int, report: StageReport, checkpoint: str, paths: _Paths) -> StageReport:
    ws.stage_all()
    stage = report.stage
    gate = check_diff(
        ws, checkpoint, allowed=paths.allowed(stage), protected=paths.protected_for(stage), ignorable=paths.ignorable
    )
    if not gate.passed:
        return StageReport(stage=stage, passed=False, summary="diff gate: " + "; ".join(gate.findings))
    sha = ws.commit_checkpoint(f"sdlc: {stage} checkpoint (run {run_id})")
    return replace(report, checkpoint_sha=sha)


def _reset(ws: Workspace, checkpoint: str) -> None:
    try:
        ws.reset_to(checkpoint)
    except Exception:
        logger.exception("could not reset workspace to %s", checkpoint)


@contextmanager
def _heartbeating(client: ControlPlaneClient, run_id: int, interval_s: float) -> Iterator[None]:
    """Heartbeat from a background thread while a stage runs: gate commands and agent sessions take minutes."""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(interval_s):
            try:
                client.heartbeat(run_id)
            except Exception:
                logger.warning("heartbeat for run %s failed", run_id, exc_info=True)

    thread = threading.Thread(target=beat, name=f"heartbeat-{run_id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def _flag_build_files(
    client: ControlPlaneClient, ws: Workspace, run_id: int, base_sha: str, attempt: int, pack: StackPack
) -> None:
    """Build-file changes are flagged for the pre-PR approval (architecture §3); there is no automated check in V1."""
    changed = sorted({c.path for c in ws.changed_paths(base_sha) if c.path in pack.dependency_files})
    if not changed:
        return
    body = "# Build files changed\n\nReview these at the pre-PR approval:\n\n" + "".join(f"- {p}\n" for p in changed)
    client.put_artifact(run_id, f"build-files-{attempt}.md", body.encode())
    client.log(run_id, Stage.IMPLEMENT, "warning", f"build files changed: {', '.join(changed)}")


def _escalate_budget(client: ControlPlaneClient, run_id: int, stage: Stage, used: int, limit: int) -> RunStatus:
    error = f"token budget exceeded: {used} > {limit}"
    client.log(run_id, stage, "warning", error)
    client.finish_run(run_id, RunStatus.ESCALATED, error=error)
    return RunStatus.ESCALATED


def _run_triage(
    triage: TriageFn, ctx: StageContext, gate: GateResult, report: StageReport
) -> tuple[Triage | None, StageReport]:
    """Classifies a failed build gate; the call's usage goes on the build stage's report. Errors mean no triage."""
    run_id = ctx.job.run_id
    try:
        found, usage = triage(ctx, gate)
    except Exception as exc:
        ctx.client.log(run_id, ctx.stage, "warning", f"triage failed: {_error(exc)}; routing to implement")
        return None, report
    report = replace(
        report,
        input_tokens=(report.input_tokens or 0) + usage.input_tokens,
        output_tokens=(report.output_tokens or 0) + usage.output_tokens,
        cost_usd=(report.cost_usd or 0.0) + usage.cost_usd,
    )
    if found is None:
        ctx.client.log(run_id, ctx.stage, "warning", "triage: no valid answer; routing to implement")
    else:
        ctx.client.log(run_id, ctx.stage, "info", f"triage: {found.category}: {found.reason}")
    return found, report


def _cap(config: RepoConfig, stage: Stage) -> int:
    caps: int = getattr(config.retry_caps, stage.value)
    return caps


def run_worker(
    run_id: int,
    client: ControlPlaneClient,
    *,
    workspace_factory: WorkspaceFactory,
    handlers: Mapping[Stage, StageHandler] | None = None,
    allowlists: Mapping[Stage, Sequence[str]] | None = None,
    protected: Sequence[str] = (),
    pack: StackPack | None = None,
    gate_runner: GateRunner | None = None,
    heartbeat_interval_s: float = HEARTBEAT_INTERVAL_S,
    triage: TriageFn | None = None,
) -> RunStatus:
    """Run every stage from the job's entry stage. Client errors propagate to the launcher.

    `pack` supplies the per-stage allowlists, protected paths and ignorable build outputs; explicit `allowlists` win.
    """
    handlers = handlers or {}
    paths = _Paths(allowlists or {}, protected, pack)
    job = client.get_job(run_id)
    try:
        config = load_repo_config(job.config)
        if pack is not None and job.stack != pack.name:
            raise ValueError(f"stack {job.stack!r} is not supported by this worker ({pack.name})")
        ws = workspace_factory(job)
        ws.clone(job.repository_url, job.base_branch)
        ws.create_branch(job.run_branch)
        base_sha = checkpoint = ws.head()
    except Exception as exc:
        error = f"workspace setup failed: {_error(exc)}"
        client.log(run_id, None, "error", error)
        client.finish_run(run_id, RunStatus.FAILED, error=error)
        return RunStatus.FAILED

    attempts: Counter[Stage] = Counter()
    gate_failures: Counter[Stage] = Counter()
    iterations = 0
    tokens = 0
    feedback: dict[Stage, str] = {}
    queue = list(stages_from(job.entry_stage))
    while queue:
        stage = queue.pop(0)
        attempts[stage] += 1
        client.heartbeat(run_id)
        client.stage_started(run_id, stage)
        ctx = StageContext(
            job=job,
            stage=stage,
            client=client,
            workspace=ws,
            repo_config=config,
            base_sha=base_sha,
            attempt=attempts[stage],
            feedback=feedback.get(stage),
        )
        gate_result: GateResult | None = None
        try:
            with _heartbeating(client, run_id, heartbeat_interval_s):
                if stage not in handlers and gate_runner is not None and stage in GATE_STAGES:
                    gate_result = gate_runner(stage, ctx)
                    report = StageReport(stage=stage, passed=gate_result.passed, summary=gate_result.summary)
                else:
                    result = handlers.get(stage, dummy_stage)(ctx)
                    if isinstance(result, StageOutcome):
                        report, gate_result = result.report, result.gate
                    else:
                        report = result
                if report.passed:
                    report = _checkpoint(ws, run_id, report, checkpoint, paths)
        except Exception as exc:
            gate_result = None
            report = StageReport(stage=stage, passed=False, summary=_error(exc))

        tokens += (report.input_tokens or 0) + (report.output_tokens or 0)
        if report.passed and report.checkpoint_sha is not None:
            checkpoint = report.checkpoint_sha
            feedback.pop(stage, None)
            client.stage_finished(run_id, report)
            if stage is Stage.IMPLEMENT and pack is not None:
                _flag_build_files(client, ws, run_id, base_sha, attempts[stage], pack)
            if tokens > config.budgets.max_tokens:
                return _escalate_budget(client, run_id, stage, tokens, config.budgets.max_tokens)
            continue

        if gate_result is not None and not gate_result.passed and stage in RETRY_TARGET:
            # A check's verdict, not an error: feedback, then retry the target stage unless a cap is hit.
            iterations += 1
            gate_failures[stage] += 1
            target = RETRY_TARGET[stage]
            found: Triage | None = None
            if stage is Stage.BUILD and triage is not None and config.optional_gates.triage:
                before = (report.input_tokens or 0) + (report.output_tokens or 0)
                found, report = _run_triage(triage, ctx, gate_result, report)
                tokens += (report.input_tokens or 0) + (report.output_tokens or 0) - before
            feedback[target] = render_feedback([gate_result], iteration=iterations)
            if found is not None:
                feedback[target] += f"\n## Triage\n\n{found.category}: {found.reason}\n"
            client.put_artifact(run_id, f"feedback-{iterations}.md", feedback[target].encode())
            client.stage_finished(run_id, report)
            _reset(ws, checkpoint)
            if found is not None and found.category != "impl_bug":
                error = f"triage: {found.category}: {found.reason}"
                client.finish_run(run_id, RunStatus.ESCALATED, error=error)
                return RunStatus.ESCALATED
            if gate_failures[stage] > _cap(config, stage) or iterations > config.retry_caps.global_:
                client.log(run_id, stage, "warning", f"retry cap reached after {iterations} gate failure(s)")
                client.finish_run(run_id, RunStatus.ESCALATED, error=report.summary)
                return RunStatus.ESCALATED
            if tokens > config.budgets.max_tokens:
                return _escalate_budget(client, run_id, stage, tokens, config.budgets.max_tokens)
            queue = list(stages_from(target))
            continue

        _reset(ws, checkpoint)
        client.stage_finished(run_id, report)
        client.finish_run(run_id, RunStatus.FAILED, error=report.summary)
        return RunStatus.FAILED
    client.finish_run(run_id, RunStatus.DONE)
    return RunStatus.DONE
