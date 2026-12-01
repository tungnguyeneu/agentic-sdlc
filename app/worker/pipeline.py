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

import hashlib
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from app.agents.base import AgentUsage
from app.agents.triage import Triage
from app.core.human import Decision, HumanDecision, HumanRequest, RequestKind, allowed_reentry, required_approvals
from app.core.repo_config import RepoConfig, load_repo_config
from app.core.states import PIPELINE, RunStatus, Stage, stages_from
from app.gates.base import GateResult
from app.gates.diff import check_diff
from app.gates.feedback import render_feedback
from app.gates.plan import PLAN_PATH, check_plan, plan_protected
from app.stacks.base import StackPack
from app.worker.client import ControlPlaneClient, JobSpec, StageReport
from app.worker.human import HumanLoop, RunEnded, render_human_feedback, wait_for_human
from app.workspace.base import Workspace

DEFAULT_ALLOWED: tuple[str, ...] = (".sdlc/**",)
HEARTBEAT_INTERVAL_S = 30.0  # well under the control plane's heartbeat timeout (300 s by default)
GATE_STAGES: tuple[Stage, ...] = (Stage.BUILD, Stage.STYLE, Stage.COVERAGE, Stage.REVIEW, Stage.SONAR)
RETRY_TARGET: Mapping[Stage, Stage] = {
    Stage.PLAN: Stage.PLAN,
    Stage.TESTS: Stage.TESTS,
    **{gate: Stage.IMPLEMENT for gate in GATE_STAGES},
}
MAX_DIFF_ARTIFACT_CHARS = 2_000_000
PLAN_EDIT_MESSAGE = "sdlc: plan edited by {actor} (run {run_id})"
# The re-entry stage a change request suggests (architecture §6); the human may pick another allowed one.
SUGGESTED_REENTRY: Mapping[RequestKind, Stage] = {
    RequestKind.PLAN: Stage.PLAN,
    RequestKind.TESTS: Stage.TESTS,
    RequestKind.PRE_PR: Stage.IMPLEMENT,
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


def _checkpoint(
    ws: Workspace, run_id: int, report: StageReport, checkpoint: str, paths: _Paths, *, message: str | None = None
) -> StageReport:
    ws.stage_all()
    stage = report.stage
    gate = check_diff(
        ws, checkpoint, allowed=paths.allowed(stage), protected=paths.protected_for(stage), ignorable=paths.ignorable
    )
    if not gate.passed:
        return StageReport(stage=stage, passed=False, summary="diff gate: " + "; ".join(gate.findings))
    sha = ws.commit_checkpoint(message or f"sdlc: {stage} checkpoint (run {run_id})")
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


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _plan_title(content: bytes) -> str | None:
    try:
        title = json.loads(content).get("title")
    except (ValueError, AttributeError):
        return None
    return title if isinstance(title, str) and title.strip() else None


def _cap(config: RepoConfig, stage: Stage) -> int:
    caps: int = getattr(config.retry_caps, stage.value)
    return caps


class _RunLoop:
    """The per-run state and the stage loop. Inputs come from the job and the workspace; nothing outlives the run."""

    def __init__(
        self,
        run_id: int,
        client: ControlPlaneClient,
        job: JobSpec,
        ws: Workspace,
        config: RepoConfig,
        paths: _Paths,
        *,
        handlers: Mapping[Stage, StageHandler] | None = None,
        gate_runner: GateRunner | None = None,
        heartbeat_interval_s: float = HEARTBEAT_INTERVAL_S,
        triage: TriageFn | None = None,
        human: HumanLoop | None = None,
    ) -> None:
        self.run_id = run_id
        self.client = client
        self.job = job
        self.ws = ws
        self.config = config
        self.paths = paths
        self.handlers = handlers or {}
        self.gate_runner = gate_runner
        self.heartbeat_interval_s = heartbeat_interval_s
        self.triage = triage
        self.base_sha = self.checkpoint = ws.head()
        self.stage_checkpoints: dict[Stage, str] = {}
        self.parents: dict[str, str] = {}  # checkpoint -> the commit it was built on (descent without git)
        self.attempts: Counter[Stage] = Counter()
        self.gate_failures: Counter[Stage] = Counter()
        self.iterations = 0
        self.tokens = 0
        self.feedback: dict[Stage, str] = {}
        self.queue: list[Stage] = list(stages_from(job.entry_stage))
        self.last_pushed: str | None = None
        self.human_paths: set[str] = set()
        self.human = human
        self.required = required_approvals(job.autonomy, config.optional_gates.approve_tests) if human else frozenset()
        self.approved: dict[RequestKind, str] = {}  # sha256 of the content each kind last approved
        self.change_rounds: Counter[RequestKind] = Counter()
        self.change_requests = 0
        self.plan_version: int | None = None

    def run(self) -> RunStatus:
        try:
            return self._loop()
        except RunEnded as ended:
            # The control plane already moved the run (CANCELLED by a human, PARKED by the expiry sweep).
            logger.info("run %s ended while waiting for a human: %s", self.run_id, ended)
            return ended.status

    def _loop(self) -> RunStatus:
        while self.queue:
            stage = self.queue.pop(0)
            self.attempts[stage] += 1
            self.client.heartbeat(self.run_id)
            self.client.stage_started(self.run_id, stage)
            ctx = self._context(stage)
            report, gate, _outcome = self._run_stage(stage, ctx)
            self.tokens += (report.input_tokens or 0) + (report.output_tokens or 0)
            if report.passed and report.checkpoint_sha is not None:
                end = self._passed(stage, report)
            elif gate is not None and not gate.passed and stage in RETRY_TARGET:
                end = self._check_failed(stage, ctx, report, gate)
            else:
                end = self._failed(report)
            if end is not None:
                return end
        self.client.finish_run(self.run_id, RunStatus.DONE)
        return RunStatus.DONE

    def _context(self, stage: Stage) -> StageContext:
        return StageContext(
            job=self.job,
            stage=stage,
            client=self.client,
            workspace=self.ws,
            repo_config=self.config,
            base_sha=self.base_sha,
            attempt=self.attempts[stage],
            feedback=self.feedback.get(stage),
        )

    def _run_stage(self, stage: Stage, ctx: StageContext) -> tuple[StageReport, GateResult | None, StageOutcome | None]:
        gate_result: GateResult | None = None
        outcome: StageOutcome | None = None
        try:
            with _heartbeating(self.client, self.run_id, self.heartbeat_interval_s):
                if stage not in self.handlers and self.gate_runner is not None and stage in GATE_STAGES:
                    gate_result = self.gate_runner(stage, ctx)
                    report = StageReport(stage=stage, passed=gate_result.passed, summary=gate_result.summary)
                else:
                    result = self.handlers.get(stage, dummy_stage)(ctx)
                    if isinstance(result, StageOutcome):
                        outcome = result
                        report, gate_result = result.report, result.gate
                    else:
                        report = result
                if report.passed:
                    report = _checkpoint(self.ws, self.run_id, report, self.checkpoint, self.paths)
        except Exception as exc:
            return StageReport(stage=stage, passed=False, summary=_error(exc)), None, None
        return report, gate_result, outcome

    def _record_checkpoint(self, stage: Stage, sha: str) -> None:
        self.parents[sha] = self.checkpoint
        self.checkpoint = sha
        self.stage_checkpoints[stage] = sha

    def _passed(self, stage: Stage, report: StageReport) -> RunStatus | None:
        assert report.checkpoint_sha is not None
        self._record_checkpoint(stage, report.checkpoint_sha)
        self.feedback.pop(stage, None)
        self.client.stage_finished(self.run_id, report)
        pack = self.paths.pack
        if stage is Stage.IMPLEMENT and pack is not None:
            _flag_build_files(self.client, self.ws, self.run_id, self.base_sha, self.attempts[stage], pack)
        if stage is Stage.PLAN:
            self._store_plan()
        end = self._approval_after(stage)
        if end is not None:
            return end
        return self._over_budget(stage)

    def _store_plan(self) -> None:
        path = self.ws.root / PLAN_PATH
        if path.is_file() and not path.is_symlink():
            self.plan_version = self.client.put_artifact(self.run_id, "plan.json", path.read_bytes())

    def _approval_after(self, stage: Stage) -> RunStatus | None:
        """The plan and tests approvals (architecture §6), when this run's autonomy level asks for them."""
        if stage is Stage.PLAN and RequestKind.PLAN in self.required:
            path = self.ws.root / PLAN_PATH
            content = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
            artifacts = (("plan.json", self.plan_version),) if self.plan_version else ()
            summary = f"Plan: {_plan_title(content) or '(no title)'}"
            return self._approve(RequestKind.PLAN, stage, content, artifacts, summary)
        if stage is Stage.TESTS and RequestKind.TESTS in self.required:
            diff, truncated = self.ws.diff_text(self.checkpoint_before(Stage.TESTS), max_chars=MAX_DIFF_ARTIFACT_CHARS)
            content = (diff + ("\n[diff truncated]\n" if truncated else "")).encode()
            if self._still_valid(RequestKind.TESTS, content):
                return None
            version = self.client.put_artifact(self.run_id, "tests.diff", content)
            files = sum(1 for line in diff.splitlines() if line.startswith("diff --git "))
            summary = f"Tests written: {files} file(s) changed"
            return self._approve(RequestKind.TESTS, stage, content, (("tests.diff", version),), summary)
        return None

    def _still_valid(self, kind: RequestKind, content: bytes) -> bool:
        if self.approved.get(kind) != _sha256(content):
            return False
        self.client.log(self.run_id, None, "info", f"{kind.value} approval still valid")
        return True

    def _options(self, kind: RequestKind) -> tuple[Decision, ...]:
        changes = (Decision.REQUEST_CHANGES,) if self.change_rounds[kind] < self.config.retry_caps.change_rounds else ()
        if kind is RequestKind.PLAN:
            return (Decision.APPROVE, Decision.EDIT, *changes, Decision.REJECT)
        if kind is RequestKind.TESTS:
            return (Decision.APPROVE, *changes)
        return (Decision.APPROVE, *changes, Decision.ABORT)

    def _approve(
        self,
        kind: RequestKind,
        stage: Stage,
        content: bytes,
        artifacts: tuple[tuple[str, int], ...],
        summary: str,
    ) -> RunStatus | None:
        """Ask for an approval and act on the decision. None: continue with the (possibly changed) queue."""
        if self._still_valid(kind, content):
            return None
        assert self.human is not None
        request = HumanRequest(
            kind=kind,
            stage=stage,
            summary=summary,
            options=self._options(kind),
            artifacts=artifacts,
            checkpoint_sha=self.checkpoint,
            suggested_reentry=SUGGESTED_REENTRY[kind],
        )
        decision = wait_for_human(self.client, self.run_id, request, poll_s=self.human.poll_s)
        if decision.decision is Decision.APPROVE:
            self.approved[kind] = _sha256(content)
            return None
        if decision.decision is Decision.EDIT and kind is RequestKind.PLAN:
            return self._edit_plan(decision)
        if decision.decision is Decision.REQUEST_CHANGES:
            self._change_request(kind, stage, decision)
            return None
        raise ValueError(f"unexpected decision {decision.decision.value} for {kind.value}")

    def _change_request(self, kind: RequestKind, stage: Stage, decision: HumanDecision) -> None:
        reentry = decision.reentry_stage or SUGGESTED_REENTRY[kind]
        if reentry not in allowed_reentry(kind, Decision.REQUEST_CHANGES, stage):
            raise ValueError(f"re-entry stage {reentry.value} is not allowed for {kind.value}")
        self.change_rounds[kind] += 1
        self.change_requests += 1
        text = render_human_feedback(f"Change request (round {self.change_rounds[kind]})", decision)
        self.client.put_artifact(self.run_id, f"change-request-{self.change_requests}.md", text.encode())
        self.client.log(self.run_id, stage, "info", f"change request {self.change_requests}: re-entering {reentry}")
        self.feedback[reentry] = text
        self._reenter(reentry)

    def _reenter(self, stage: Stage) -> None:
        """Go back to `stage`: reset to the checkpoint before it and re-run every stage from it, gates included."""
        target = self.checkpoint_before(stage)
        self.ws.reset_to(target)
        self.checkpoint = target
        for later in stages_from(stage):
            self.stage_checkpoints.pop(later, None)
        self.queue = list(stages_from(stage))

    def _edit_plan(self, decision: HumanDecision) -> RunStatus | None:
        """The human's plan replaces the agent's: written, checked and committed like a Plan checkpoint."""
        assert decision.plan is not None
        path = self.ws.root / PLAN_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(decision.plan, indent=2) + "\n")
        gate, _doc = check_plan(self.ws.root)
        message = PLAN_EDIT_MESSAGE.format(actor=decision.actor or "a human", run_id=self.run_id)
        report = StageReport(stage=Stage.PLAN, passed=gate.passed, summary=gate.summary)
        if gate.passed:
            report = _checkpoint(self.ws, self.run_id, report, self.checkpoint, self.paths, message=message)
        if not report.passed or report.checkpoint_sha is None:
            _reset(self.ws, self.checkpoint)
            error = f"edited plan refused: {report.summary}"
            self.client.log(self.run_id, Stage.PLAN, "error", error)
            self.client.finish_run(self.run_id, RunStatus.FAILED, error=error)
            return RunStatus.FAILED
        self._record_checkpoint(Stage.PLAN, report.checkpoint_sha)
        content = path.read_bytes()
        self.plan_version = self.client.put_artifact(self.run_id, "plan.json", content)
        self.approved[RequestKind.PLAN] = _sha256(content)
        self.client.log(self.run_id, Stage.PLAN, "info", message)
        return None

    def _over_budget(self, stage: Stage) -> RunStatus | None:
        limit = self.config.budgets.max_tokens
        if self.tokens <= limit:
            return None
        error = f"token budget exceeded: {self.tokens} > {limit}"
        self.client.log(self.run_id, stage, "warning", error)
        return self._escalate(stage, error, suggested=None)

    def _check_failed(self, stage: Stage, ctx: StageContext, report: StageReport, gate: GateResult) -> RunStatus | None:
        """A check's verdict, not an error: feedback, then retry the target stage unless a cap is hit."""
        self.iterations += 1
        self.gate_failures[stage] += 1
        target = RETRY_TARGET[stage]
        found: Triage | None = None
        if stage is Stage.BUILD and self.triage is not None and self.config.optional_gates.triage:
            before = (report.input_tokens or 0) + (report.output_tokens or 0)
            found, report = _run_triage(self.triage, ctx, gate, report)
            self.tokens += (report.input_tokens or 0) + (report.output_tokens or 0) - before
        self.feedback[target] = render_feedback([gate], iteration=self.iterations)
        if found is not None:
            self.feedback[target] += f"\n## Triage\n\n{found.category}: {found.reason}\n"
        self.client.put_artifact(self.run_id, f"feedback-{self.iterations}.md", self.feedback[target].encode())
        self.client.stage_finished(self.run_id, report)
        _reset(self.ws, self.checkpoint)
        if found is not None and found.category != "impl_bug":
            return self._escalate(stage, f"triage: {found.category}: {found.reason}", suggested=target)
        if self.gate_failures[stage] > _cap(self.config, stage) or self.iterations > self.config.retry_caps.global_:
            self.client.log(self.run_id, stage, "warning", f"retry cap reached after {self.iterations} gate failure(s)")
            return self._escalate(stage, report.summary or f"{stage} failed", suggested=target)
        end = self._over_budget(stage)
        if end is not None:
            return end
        self.queue = list(stages_from(target))
        return None

    def _escalate(self, stage: Stage, error: str, *, suggested: Stage | None) -> RunStatus | None:
        """The run needs a human. Until M6's escalation actions exist, it ends in ESCALATED."""
        self.client.finish_run(self.run_id, RunStatus.ESCALATED, error=error)
        return RunStatus.ESCALATED

    def _failed(self, report: StageReport) -> RunStatus:
        _reset(self.ws, self.checkpoint)
        self.client.stage_finished(self.run_id, report)
        self.client.finish_run(self.run_id, RunStatus.FAILED, error=report.summary)
        return RunStatus.FAILED

    def _descends(self, sha: str, ancestor: str) -> bool:
        seen: str | None = sha
        while seen is not None:
            if seen == ancestor:
                return True
            seen = self.parents.get(seen)
        return False

    def checkpoint_before(self, stage: Stage) -> str:
        """The checkpoint of the closest earlier passed stage, else the run base; never behind the last push."""
        earlier = PIPELINE[: PIPELINE.index(stage)]
        found = next((self.stage_checkpoints[s] for s in reversed(earlier) if s in self.stage_checkpoints), None)
        candidate = found or self.base_sha
        if self.last_pushed is not None and not self._descends(candidate, self.last_pushed):
            return self.last_pushed
        return candidate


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
    human: HumanLoop | None = None,
) -> RunStatus:
    """Run every stage from the job's entry stage. Client errors propagate to the launcher.

    `pack` supplies the per-stage allowlists, protected paths and ignorable build outputs; explicit `allowlists` win.
    Without `human` the run asks no one: no approvals, and an escalation ends the worker (the pre-M6 behaviour).
    """
    paths = _Paths(allowlists or {}, protected, pack)
    job = client.get_job(run_id)
    try:
        config = load_repo_config(job.config)
        if pack is not None and job.stack != pack.name:
            raise ValueError(f"stack {job.stack!r} is not supported by this worker ({pack.name})")
        ws = workspace_factory(job)
        ws.clone(job.repository_url, job.base_branch)
        ws.create_branch(job.run_branch)
        loop = _RunLoop(
            run_id,
            client,
            job,
            ws,
            config,
            paths,
            handlers=handlers,
            gate_runner=gate_runner,
            heartbeat_interval_s=heartbeat_interval_s,
            triage=triage,
            human=human,
        )
    except Exception as exc:
        error = f"workspace setup failed: {_error(exc)}"
        client.log(run_id, None, "error", error)
        client.finish_run(run_id, RunStatus.FAILED, error=error)
        return RunStatus.FAILED
    return loop.run()
