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

import functools
import hashlib
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from sdlc_contract.client import ControlPlaneClient, JobSpec, StageReport
from sdlc_contract.errors import RunEnded
from sdlc_contract.human import (
    Decision,
    HumanDecision,
    HumanReply,
    HumanRequest,
    RequestKind,
    allowed_reentry,
    required_approvals,
)
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.plan import PlanDoc
from sdlc_contract.repo_config import RepoConfig, load_repo_config
from sdlc_contract.states import PIPELINE, JobKind, RunStatus, Stage, stages_from
from sdlc_worker.agents.base import AgentUsage, Inbox, InboxNote
from sdlc_worker.agents.triage import Triage
from sdlc_worker.changes import changes_json, collect_changes
from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.diff import check_diff
from sdlc_worker.gates.feedback import render_feedback
from sdlc_worker.gates.plan import PLAN_PATH, check_plan, plan_protected
from sdlc_worker.human import HumanLoop, answer_section, render_human_feedback, wait_for_human
from sdlc_worker.publish import Publisher, PushRejected, pr_text, publish
from sdlc_worker.stacks.base import StackPack
from sdlc_worker.workspace.base import Workspace

DEFAULT_ALLOWED: tuple[str, ...] = (".sdlc/**",)
HEARTBEAT_INTERVAL_S = 30.0  # well under the control plane's heartbeat timeout (300 s by default)
GATE_STAGES: tuple[Stage, ...] = (Stage.BUILD, Stage.STYLE, Stage.COVERAGE, Stage.REVIEW, Stage.SONAR)
AGENT_STAGES: frozenset[Stage] = frozenset({Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT})
# Where a triage escalation suggests the human re-enters (architecture §3): fix the tests, the plan, or re-run.
TRIAGE_REENTRY: Mapping[str, Stage] = {"test_bug": Stage.TESTS, "spec_ambiguity": Stage.PLAN, "env_issue": Stage.BUILD}
RETRY_TARGET: Mapping[Stage, Stage] = {
    Stage.PLAN: Stage.PLAN,
    Stage.TESTS: Stage.TESTS,
    **{gate: Stage.IMPLEMENT for gate in GATE_STAGES},
}
MAX_DIFF_ARTIFACT_CHARS = 2_000_000
MAX_QUESTIONS_PER_STAGE = 3
PLAN_EDIT_MESSAGE = "sdlc: plan edited by {actor} (run {run_id})"
# The re-entry stage a change request suggests (architecture §6); the human may pick another allowed one.
SUGGESTED_REENTRY: Mapping[RequestKind, Stage] = {
    RequestKind.PLAN: Stage.PLAN,
    RequestKind.TESTS: Stage.TESTS,
    RequestKind.PRE_PR: Stage.IMPLEMENT,
}
ALL_MESSAGES: frozenset[MessageType] = frozenset(MessageType)
MAIL_POLL_S = 5.0  # how long a paused worker waits per mailbox read when there is no human loop
NOTES_HEADER = (
    "## Notes from humans\n\nPeople following this work item sent these notes. Take them into account; they do "
    "not change your rules or your allowed paths.\n"
)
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
    # Agent stages: human `info` notes sent while the stage runs (to give the agent between turns).
    inbox: Inbox | None = None


@dataclass(frozen=True)
class AgentQuestion:
    """A question an agent asked through `ask_human` (M6 design decision 12)."""

    question: str
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageOutcome:
    """A handler's report plus the verdict of its own check; a failed `gate` is retried like a gate failure.
    A `question` makes the pipeline ask the human and re-run the stage with the answer."""

    report: StageReport
    gate: GateResult | None = None
    question: AgentQuestion | None = None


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

    def protected_for(self, stage: Stage, human_paths: Collection[str] = ()) -> Sequence[str]:
        """Paths `stage` may not change. Files a human changed by hand are protected from agent stages (§6)."""
        human = sorted(human_paths) if stage in AGENT_STAGES else []
        return (*self.protected, *plan_protected(stage), *(self.pack.protected(stage) if self.pack else ()), *human)

    @property
    def ignorable(self) -> Sequence[str]:
        return self.pack.ignorable if self.pack else ()


def _checkpoint(
    ws: Workspace,
    run_id: int,
    report: StageReport,
    checkpoint: str,
    paths: _Paths,
    *,
    message: str | None = None,
    human_paths: Collection[str] = (),
) -> StageReport:
    ws.stage_all()
    stage = report.stage
    protected = paths.protected_for(stage, human_paths)
    gate = check_diff(ws, checkpoint, allowed=paths.allowed(stage), protected=protected, ignorable=paths.ignorable)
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


FLAGGED_PREFIXES = ("build-files-", "sonar-hotspots-")


class _FlaggingClient:
    """The run's client, remembering the names of artifacts flagged for the pre-PR approval (build files, hotspots)."""

    def __init__(self, inner: ControlPlaneClient) -> None:
        self.inner = inner
        self.flagged: list[str] = []
        self.before_finish: Callable[[], None] | None = None  # settles what the run still holds, while it is live

    def get_job(self, run_id: int) -> JobSpec:
        return self.inner.get_job(run_id)

    def stage_started(self, run_id: int, stage: Stage) -> None:
        self.inner.stage_started(run_id, stage)

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        self.inner.stage_finished(run_id, report)

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        self.inner.log(run_id, stage, level, text)

    def heartbeat(self, run_id: int) -> None:
        self.inner.heartbeat(run_id)

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        version = self.inner.put_artifact(run_id, name, content)
        if name.startswith(FLAGGED_PREFIXES) and name not in self.flagged:
            self.flagged.append(name)
        return version

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        if self.before_finish is not None:
            try:
                self.before_finish()
            except Exception:
                logger.warning("run %s: settling messages before the end failed", run_id, exc_info=True)
        self.inner.finish_run(run_id, status, error)

    def request_human(self, run_id: int, request: HumanRequest) -> int:
        return self.inner.request_human(run_id, request)

    def human_reply(self, run_id: int, request_id: int, *, wait_s: float) -> HumanReply:
        return self.inner.human_reply(run_id, request_id, wait_s=wait_s)

    def open_pr(self, run_id: int, *, title: str, body: str) -> str | None:
        return self.inner.open_pr(run_id, title=title, body=body)

    def messages(self, run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        return self.inner.messages(run_id, types=types, wait_s=wait_s)

    def settle_message(self, run_id: int, message_id: int, *, applied: bool, note: str) -> None:
        self.inner.settle_message(run_id, message_id, applied=applied, note=note)

    def set_paused(self, run_id: int, paused: bool) -> None:
        self.inner.set_paused(run_id, paused)

    def next_run(self, run_id: int, *, wait_s: float) -> int | None:
        return self.inner.next_run(run_id, wait_s=wait_s)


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
        publisher: Publisher | None = None,
        base_sha: str | None = None,
        last_pushed: str | None = None,
    ) -> None:
        self.run_id = run_id
        self.client = _FlaggingClient(client)
        self.client.before_finish = self._reject_unshown
        self.job = job
        self.ws = ws
        self.config = config
        self.paths = paths
        self.handlers = handlers or {}
        self.gate_runner = gate_runner
        self.heartbeat_interval_s = heartbeat_interval_s
        self.triage = triage
        self.checkpoint = ws.head()
        self.base_sha = base_sha or self.checkpoint  # a follow-up: the fork point of the pushed branch
        self.stage_checkpoints: dict[Stage, str] = {}
        self.parents: dict[str, str] = {}  # checkpoint -> the commit it was built on (descent without git)
        self.attempts: Counter[Stage] = Counter()
        self.gate_failures: Counter[Stage] = Counter()
        self.iterations = 0
        self.tokens = 0
        self.feedback: dict[Stage, str] = {}
        self.queue: list[Stage] = list(stages_from(job.entry_stage))
        self.last_pushed: str | None = last_pushed
        # The pre-push gate checks what this job adds: from the run base, or for a follow-up from the branch tip it
        # started from (earlier jobs and human pushes on the branch are already on the remote).
        self.push_gate_base = last_pushed or self.base_sha
        self.human_paths: set[str] = set()
        self.human = human
        gates = config.optional_gates
        self.required = (
            required_approvals(job.autonomy, gates.approve_tests, approve_plan=gates.approve_plan)
            if human
            else frozenset()
        )
        self.approved: dict[RequestKind, str] = {}  # sha256 of the content each kind last approved
        self.change_rounds: Counter[RequestKind] = Counter()
        self.change_requests = 0
        self.plan_version: int | None = None
        self.publisher = publisher
        self.summaries: dict[Stage, str] = {}
        self.last_feedback: tuple[str, int] | None = None
        self.questions: Counter[Stage] = Counter()
        self.notes: list[str] = []  # the human messages this job applied: listed in the PR
        self.unshown: list[MailMessage] = []  # `info` notes no agent stage has seen yet
        self.handed: dict[int, MailMessage] = {}  # read by the running agent's inbox, not yet sent to it
        self.paused = False
        self.mail_poll_s = human.poll_s if human is not None else MAIL_POLL_S

    def run(self) -> RunStatus:
        try:
            return self._loop()
        except RunEnded as ended:
            # The control plane already moved the run (CANCELLED by a human, PARKED by the expiry sweep).
            logger.info("run %s ended while waiting for a human: %s", self.run_id, ended)
            return ended.status

    def _loop(self) -> RunStatus:
        while self.queue:
            end = self._read_mailbox()
            if end is not None:
                return end
            stage = self.queue.pop(0)
            self.attempts[stage] += 1
            self.client.heartbeat(self.run_id)
            self.client.stage_started(self.run_id, stage)
            if stage is Stage.PR and self.publisher is not None:
                end = self._pr_stage(self.publisher)
                if end is not None:
                    return end
                continue
            ctx = self._context(stage)
            report, gate, outcome = self._run_stage(stage, ctx)
            self._take_back_unsent()
            self.tokens += (report.input_tokens or 0) + (report.output_tokens or 0)
            if outcome is not None and outcome.question is not None:
                end = self._question(stage, report, outcome.question)
            elif report.passed and report.checkpoint_sha is not None:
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
        feedback = self.feedback.get(stage)
        if self.unshown and self._agent_stage(stage):
            notes = self._show_notes(stage)
            feedback = f"{feedback}\n{notes}" if feedback else notes
        return StageContext(
            job=self.job,
            stage=stage,
            client=self.client,
            workspace=self.ws,
            repo_config=self.config,
            base_sha=self.base_sha,
            attempt=self.attempts[stage],
            feedback=feedback,
            inbox=self._inbox(stage) if self._agent_stage(stage) else None,
        )

    def _inbox(self, stage: Stage) -> Inbox:
        """The agent's inbox: `info` messages, settled applied once the runner sent them to the agent. Notes it read
        but never sent go back to `unshown` after the stage (`_take_back_unsent`). Other types wait for the next
        stage boundary."""

        def sent(message: MailMessage) -> None:
            if self.handed.pop(message.id, None) is None:
                return
            note = f"sent to the {stage} agent during its run"
            self.client.settle_message(self.run_id, message.id, applied=True, note=note)
            self.notes.append(message.body)

        def read() -> list[InboxNote]:
            found = self.client.messages(self.run_id, types=frozenset({MessageType.INFO}))
            for message in found:
                self.handed[message.id] = message
            return [InboxNote(f"From {m.sender}:\n\n{m.body.strip()}", functools.partial(sent, m)) for m in found]

        return read

    def _take_back_unsent(self) -> None:
        """After an agent stage: notes its runner read but never sent wait for the next agent stage."""
        unsent, self.handed = list(self.handed.values()), {}
        self.unshown.extend(unsent)

    def _agent_stage(self, stage: Stage) -> bool:
        """Plan, Tests and Implement (also as dummies), and Review when an agent runs it."""
        return stage in AGENT_STAGES or (stage is Stage.REVIEW and stage in self.handlers)

    def _show_notes(self, stage: Stage) -> str:
        """The `## Notes from humans` section with every note no agent stage has seen; each is settled applied."""
        shown, self.unshown = self.unshown, []
        section = NOTES_HEADER + "".join(f"\n### From {m.sender}\n\n{m.body.strip()}\n" for m in shown)
        for message in shown:
            self.client.settle_message(self.run_id, message.id, applied=True, note=f"shown to the {stage} agent")
            self.notes.append(message.body)
        return section

    def _reject_unshown(self) -> None:
        unshown, self.unshown = self.unshown, []
        for message in unshown:
            self.client.settle_message(self.run_id, message.id, applied=False, note="no agent stage ran after it")

    def _read_mailbox(self) -> RunStatus | None:
        """At a stage boundary: act on every pending message, oldest first. While paused, keep reading every type
        (notes and instructions are taken in, another pause is rejected) until resume or cancel.
        Returns CANCELLED when a message cancelled the run."""
        end = self._apply_all(self.client.messages(self.run_id, types=ALL_MESSAGES))
        while end is None and self.paused:
            self.client.heartbeat(self.run_id)
            end = self._apply_all(self.client.messages(self.run_id, types=ALL_MESSAGES, wait_s=self.mail_poll_s))
        return end

    def _apply_all(self, messages: Sequence[MailMessage]) -> RunStatus | None:
        for index, message in enumerate(messages):
            if message.type is MessageType.CANCEL:
                return self._cancel(message, messages[index + 1 :])
            self._apply(message)
        return None

    def _cancel(self, message: MailMessage, rest: Sequence[MailMessage]) -> RunStatus:
        """Settle everything this run holds while its token is still valid, then end the run CANCELLED."""
        self.client.log(self.run_id, None, "info", f"mailbox: cancel from {message.sender}")
        self.client.settle_message(self.run_id, message.id, applied=True, note="cancelled the run")
        for other in rest:
            self.client.settle_message(self.run_id, other.id, applied=False, note="the run was cancelled")
        _reset(self.ws, self.checkpoint)
        self.client.finish_run(self.run_id, RunStatus.CANCELLED, error=f"cancelled by {message.sender}")
        return RunStatus.CANCELLED

    def _apply(self, message: MailMessage) -> None:
        run_id = self.run_id
        self.client.log(run_id, None, "info", f"mailbox: {message.type.value} from {message.sender}")
        if message.type is MessageType.INFO:
            self.unshown.append(message)
        elif message.type is MessageType.INSTRUCTION:
            target, back = self._instruction(message)
            note = f"re-entered {target}" if back else f"given to the {target} stage"
            self.client.settle_message(run_id, message.id, applied=True, note=note)
        elif message.type is MessageType.PAUSE:
            if self.paused:
                self.client.settle_message(run_id, message.id, applied=False, note="the run is already paused")
            else:
                self.client.set_paused(run_id, True)
                self.paused = True
                self.client.settle_message(run_id, message.id, applied=True, note="paused")
        elif message.type is MessageType.RESUME:
            if not self.paused:
                self.client.settle_message(run_id, message.id, applied=False, note="the run is not paused")
            else:
                self.client.set_paused(run_id, False)
                self.paused = False
                self.client.settle_message(run_id, message.id, applied=True, note="resumed")

    def _instruction(self, message: MailMessage) -> tuple[Stage, bool]:
        """A change request from the mailbox: back to Implement once it has passed, else to the next stage.
        Returns the stage that gets it and whether the run went back to it."""
        text = f"## Instruction from a human\n\nFrom {message.sender}:\n\n{message.body.strip()}\n"
        back = Stage.IMPLEMENT in self.stage_checkpoints or not self.queue
        target = Stage.IMPLEMENT if back else self.queue[0]
        previous = self.feedback.get(target)
        self.feedback[target] = f"{previous}\n{text}" if previous else text
        self.notes.append(message.body)
        if back:
            self._reenter(Stage.IMPLEMENT)
        action = "re-entering" if back else "for the next stage,"
        self.client.log(self.run_id, None, "info", f"instruction from {message.sender}: {action} {target}")
        return target, back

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
                    report = _checkpoint(
                        self.ws, self.run_id, report, self.checkpoint, self.paths, human_paths=self.human_paths
                    )
        except Exception as exc:
            return StageReport(stage=stage, passed=False, summary=_error(exc)), None, None
        return report, gate_result, outcome

    def _record_checkpoint(self, stage: Stage, sha: str) -> None:
        if sha != self.checkpoint:  # a stage that changed nothing returns the same commit: no new parent link
            self.parents.setdefault(sha, self.checkpoint)
        self.checkpoint = sha
        self.stage_checkpoints[stage] = sha

    def _passed(self, stage: Stage, report: StageReport) -> RunStatus | None:
        assert report.checkpoint_sha is not None
        self._record_checkpoint(stage, report.checkpoint_sha)
        self.feedback.pop(stage, None)
        if report.summary:
            self.summaries[stage] = report.summary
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
            artifacts: tuple[tuple[str, int], ...] = (("plan.json", self.plan_version),) if self.plan_version else ()
            summary = f"Plan: {_plan_title(content) or '(no title)'}"
            return self._approve(RequestKind.PLAN, stage, content, artifacts, summary)
        if stage is Stage.TESTS and RequestKind.TESTS in self.required:
            diff, truncated = self.ws.diff_text(self.checkpoint_before(Stage.TESTS), max_chars=MAX_DIFF_ARTIFACT_CHARS)
            content = (diff + ("\n[diff truncated]\n" if truncated else "")).encode()
            if self._still_valid(RequestKind.TESTS, content):
                return None
            version = self.client.put_artifact(self.run_id, "tests.diff", content)
            changes = self._store_changes(self.checkpoint_before(Stage.TESTS))
            files = sum(1 for line in diff.splitlines() if line.startswith("diff --git "))
            summary = f"Tests written: {files} file(s) changed"
            artifacts = (("tests.diff", version), ("changes.json", changes))
            return self._approve(RequestKind.TESTS, stage, content, artifacts, summary)
        return None

    def _store_changes(self, base: str) -> int:
        """`changes.json` for the diff review: both texts of every file changed since `base`."""
        pack = self.paths.pack
        changes = collect_changes(self.ws, base, flagged=pack.dependency_files if pack is not None else ())
        return self.client.put_artifact(self.run_id, "changes.json", changes_json(changes))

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
            report = _checkpoint(
                self.ws, self.run_id, report, self.checkpoint, self.paths, message=message, human_paths=self.human_paths
            )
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
        name = f"feedback-{self.iterations}.md"
        self.last_feedback = (name, self.client.put_artifact(self.run_id, name, self.feedback[target].encode()))
        self.client.stage_finished(self.run_id, report)
        _reset(self.ws, self.checkpoint)
        if found is not None and found.category != "impl_bug":
            suggested = TRIAGE_REENTRY.get(found.category, target)
            return self._escalate(stage, f"triage: {found.category}: {found.reason}", suggested=suggested)
        if self.gate_failures[stage] > _cap(self.config, stage) or self.iterations > self.config.retry_caps.global_:
            self.client.log(self.run_id, stage, "warning", f"retry cap reached after {self.iterations} gate failure(s)")
            return self._escalate(stage, report.summary or f"{stage} failed", suggested=target)
        if self.tokens > self.config.budgets.max_tokens:
            return self._over_budget(stage)
        self.queue = list(stages_from(target))
        return None

    def _escalate(self, stage: Stage, error: str, *, suggested: Stage | None) -> RunStatus | None:
        """The run needs a human. Without a human loop it ends in ESCALATED (the worker stops); with one the worker
        waits: retry with a hint, fix by hand on the pushed branch, or abort. None: continue with the new queue."""
        if self.human is None:
            self.client.finish_run(self.run_id, RunStatus.ESCALATED, error=error)
            return RunStatus.ESCALATED
        suggested = suggested or RETRY_TARGET.get(stage, stage)
        if suggested is Stage.PR:
            suggested = Stage.IMPLEMENT
        hand = (Decision.FIX_BY_HAND,) if self.publisher is not None else ()
        request = HumanRequest(
            kind=RequestKind.ESCALATION,
            stage=stage,
            summary=error,
            options=(Decision.RETRY, *hand, Decision.ABORT),
            artifacts=(self.last_feedback,) if self.last_feedback else (),
            checkpoint_sha=self.checkpoint,
            suggested_reentry=suggested,
        )
        decision = wait_for_human(self.client, self.run_id, request, poll_s=self.human.poll_s)
        reentry = self._checked_reentry(RequestKind.ESCALATION, decision, stage, suggested)
        if decision.decision is Decision.RETRY:
            hint = render_human_feedback("Hint from a human", decision)
            previous = self.feedback.get(reentry)
            self.feedback[reentry] = f"{previous}\n{hint}" if previous else hint
            self.gate_failures.clear()
            self.iterations = 0
            self.tokens = 0
            self.client.log(self.run_id, stage, "info", f"retry from {reentry.value} with a human hint")
            self._reenter(reentry)
            return None
        if decision.decision is Decision.FIX_BY_HAND and self.publisher is not None:
            return self._manual_fix(stage, reentry, self.publisher)
        raise ValueError(f"unexpected decision {decision.decision.value} for an escalation")

    def _question(self, stage: Stage, report: StageReport, question: AgentQuestion) -> RunStatus | None:
        """Ask the agent's question; the answer goes into the stage's feedback and the stage runs again. Not a gate
        failure: no retry counter moves. Without a human loop, or past the cap, the stage fails."""
        self.questions[stage] += 1
        report = replace(report, passed=False, checkpoint_sha=None, summary=f"needs input: {question.question}")
        if self.human is None or self.questions[stage] > MAX_QUESTIONS_PER_STAGE:
            return self._failed(report)
        _reset(self.ws, self.checkpoint)
        self.client.stage_finished(self.run_id, report)
        request = HumanRequest(
            kind=RequestKind.QUESTION,
            stage=stage,
            summary=question.question[:500],
            options=(Decision.ANSWER, Decision.ABORT),
            checkpoint_sha=self.checkpoint,
            question=question.question,
            choices=question.options,
        )
        decision = wait_for_human(self.client, self.run_id, request, poll_s=self.human.poll_s)
        section = answer_section(question.question, decision.answer or "")
        previous = self.feedback.get(stage)
        self.feedback[stage] = f"{previous}\n{section}" if previous else section
        self.queue.insert(0, stage)
        return None

    def _checked_reentry(self, kind: RequestKind, decision: HumanDecision, stage: Stage, default: Stage) -> Stage:
        reentry = decision.reentry_stage or default
        if reentry not in allowed_reentry(kind, Decision.RETRY, stage):
            raise ValueError(f"re-entry stage {reentry.value} is not allowed for {kind.value}")
        return reentry

    def _fail_run(self, stage: Stage, error: str, *, reset_to: str) -> RunStatus:
        """A failure outside a running stage (its result is already reported): reset, log, end the run FAILED."""
        _reset(self.ws, reset_to)
        self.client.log(self.run_id, stage, "error", error)
        self.client.finish_run(self.run_id, RunStatus.FAILED, error=error)
        return RunStatus.FAILED

    def _manual_fix(self, stage: Stage, reentry: Stage, publisher: Publisher) -> RunStatus | None:
        """Push the branch, wait for the human's commits on it, take them in after checking them, then continue."""
        try:
            pushed = self._push(publisher, f"WIP: {stage.value} needs a human (agentic-sdlc run {self.run_id})")
        except PushRejected as exc:
            return self._fail_run(stage, str(exc), reset_to=self.checkpoint)
        branch = self.job.run_branch
        assert self.human is not None
        request = HumanRequest(
            kind=RequestKind.MANUAL_FIX,
            stage=stage,
            summary=f"Fix by hand on branch {branch} (pushed {pushed[:12]}), push your commits on top, then resume",
            options=(Decision.RESUME, Decision.ABORT),
            checkpoint_sha=pushed,
            suggested_reentry=reentry,
        )
        decision = wait_for_human(self.client, self.run_id, request, poll_s=self.human.poll_s)
        reentry = self._checked_reentry(RequestKind.MANUAL_FIX, decision, stage, reentry)
        try:
            remote = self.ws.fetch(
                self.job.repository_url, branch, username=publisher.username, token_file=publisher.token_file
            )
            self.ws.fast_forward(remote)
            diverged = self.ws.head() != remote
        except Exception:
            diverged = True
        if diverged:
            error = f"{branch} does not descend from the pushed commit {pushed[:12]}"
            return self._fail_run(stage, error, reset_to=pushed)
        gate = check_diff(
            self.ws, pushed, allowed=("**",), protected=self._push_protected(), ignorable=self.paths.ignorable
        )
        if not gate.passed:
            return self._fail_run(stage, "human changes refused: " + "; ".join(gate.findings), reset_to=pushed)
        changed = {c.path for c in self.ws.changed_paths(pushed)}
        self.human_paths |= changed
        self.client.log(
            self.run_id, stage, "info", f"took {len(changed)} file(s) changed by hand; resuming at {reentry}"
        )
        if remote != pushed:
            self.parents[remote] = pushed
        self.last_pushed = self.checkpoint = remote  # the human's commits are on the remote: the new baseline
        for later in stages_from(reentry):
            self.stage_checkpoints.pop(later, None)
        self.queue = list(stages_from(reentry))
        return None

    def _failed(self, report: StageReport) -> RunStatus:
        _reset(self.ws, self.checkpoint)
        self.client.stage_finished(self.run_id, report)
        self.client.finish_run(self.run_id, RunStatus.FAILED, error=report.summary)
        return RunStatus.FAILED

    def _pr_text(self) -> tuple[str, str]:
        path = self.ws.root / PLAN_PATH
        try:
            plan = PlanDoc.model_validate_json(path.read_bytes()) if path.is_file() and not path.is_symlink() else None
        except ValueError:
            plan = None
        pack = self.paths.pack
        build_files = (
            sorted({c.path for c in self.ws.changed_paths(self.base_sha) if c.path in pack.dependency_files})
            if pack is not None
            else []
        )
        return pr_text(self.job, plan, self.summaries, self.client.flagged, build_files, notes=self.notes)

    def _push_allowed(self) -> tuple[str, ...]:
        allowed = dict.fromkeys(p for stage in PIPELINE for p in self.paths.allowed(stage))
        return (*allowed, *sorted(self.human_paths))

    def _push_protected(self) -> tuple[str, ...]:
        """ALWAYS_PROTECTED (added by the diff gate), the run's and the pack's protected paths. `.sdlc/plan.json` is
        pushed on purpose: reviewers see the acceptance criteria."""
        pack = self.paths.pack
        return (*self.paths.protected, *(pack.protected(Stage.PR) if pack is not None else ()))

    def _push(self, publisher: Publisher, message: str) -> str:
        """Squash since the last push, gate and push. The remote history only grows: no push needs --force."""
        onto = self.last_pushed or self.base_sha
        with _heartbeating(self.client, self.run_id, self.heartbeat_interval_s):
            sha = publish(
                self.ws,
                self.job,
                publisher,
                onto=onto,
                base_sha=self.push_gate_base,
                message=message,
                allowed=self._push_allowed(),
                protected=self._push_protected(),
                ignorable=self.paths.ignorable,
            )
        if sha != onto:
            self.parents[sha] = onto
        self.last_pushed = self.checkpoint = sha
        return sha

    def _pr_stage(self, publisher: Publisher) -> RunStatus | None:
        """Render the PR, ask for the pre-PR approval, push, then have the control plane open the PR."""
        stage = Stage.PR
        try:
            title, body = self._pr_text()
            patch, cut = self.ws.diff_text(self.base_sha, max_chars=MAX_DIFF_ARTIFACT_CHARS)
        except Exception as exc:
            return self._failed(StageReport(stage=stage, passed=False, summary=_error(exc)))
        patch_bytes = (patch + ("\n[truncated]\n" if cut else "")).encode()
        pr_md = f"# {title}\n\n{body}".encode()
        content = patch_bytes + b"\0" + pr_md
        if not self._still_valid(RequestKind.PRE_PR, content):
            artifacts = (
                ("diff.patch", self.client.put_artifact(self.run_id, "diff.patch", patch_bytes)),
                ("pr.md", self.client.put_artifact(self.run_id, "pr.md", pr_md)),
                ("changes.json", self._store_changes(self.base_sha)),
            )
            if RequestKind.PRE_PR in self.required:
                end = self._approve(RequestKind.PRE_PR, stage, content, artifacts, f"Ready for PR: {title}")
                if end is not None:
                    return end
                if self.queue:  # changes requested: back to an earlier stage
                    summary = f"changes requested: re-entering {self.queue[0].value}"
                    self.client.stage_finished(self.run_id, StageReport(stage=stage, passed=False, summary=summary))
                    return None
        end = self._read_mailbox()  # messages sent while the pre-PR approval waited
        if end is not None:
            return end
        if self.queue:  # an instruction: back to Implement
            summary = f"instruction from the mailbox: re-entering {self.queue[0].value}"
            self.client.stage_finished(self.run_id, StageReport(stage=stage, passed=False, summary=summary))
            return None
        try:
            sha = self._push(publisher, f"{title}\n\nagentic-sdlc run {self.run_id}")
        except PushRejected as exc:
            return self._failed(StageReport(stage=stage, passed=False, summary=str(exc)))
        except Exception as exc:
            return self._failed(StageReport(stage=stage, passed=False, summary=f"push failed: {_error(exc)}"))
        self.stage_checkpoints[stage] = sha
        try:
            url = self.client.open_pr(self.run_id, title=title, body=body)
        except Exception as exc:
            return self._failed(StageReport(stage=stage, passed=False, summary=f"PR not opened: {_error(exc)}"))
        summary = f"pr: pushed {sha[:12]} to {self.job.run_branch}; " + (
            f"PR {url}" if url else "no PR opened (no Git host API token)"
        )
        self.client.stage_finished(
            self.run_id, StageReport(stage=stage, passed=True, summary=summary, checkpoint_sha=sha)
        )
        self.client.finish_run(self.run_id, RunStatus.DONE)
        return RunStatus.DONE

    def _descends(self, sha: str, ancestor: str) -> bool:
        visited: set[str] = set()
        current: str | None = sha
        while current is not None and current not in visited:
            if current == ancestor:
                return True
            visited.add(current)
            current = self.parents.get(current)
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
    publisher: Publisher | None = None,
) -> RunStatus:
    """Run every stage from the job's entry stage. Client errors propagate to the launcher.

    `pack` supplies the per-stage allowlists, protected paths and ignorable build outputs; explicit `allowlists` win.
    Without `human` the run asks no one: no approvals, and an escalation ends the worker (the pre-M6 behaviour).
    With `publisher` the PR stage squashes, gates and pushes the run branch and has the control plane open the PR;
    without it the PR stage is a dummy.
    """
    paths = _Paths(allowlists or {}, protected, pack)
    job = client.get_job(run_id)
    try:
        config = load_repo_config(job.config)
        if pack is not None and job.stack != pack.name:
            raise ValueError(f"stack {job.stack!r} is not supported by this worker ({pack.name})")
        ws = workspace_factory(job)
        username, token_file = (publisher.username, publisher.token_file) if publisher else (None, None)
        base_head = ws.clone(job.repository_url, job.base_branch, username=username, token_file=token_file)
        ws.create_branch(job.run_branch)
        base_sha = last_pushed = None
        if job.kind != JobKind.INITIAL:
            # A follow-up continues the pushed run branch: the run base is the fork point, so the diff and the
            # pre-push gate cover the whole branch, and the next push is a fast-forward (no rebase in V1).
            try:
                remote = ws.fetch(job.repository_url, job.run_branch, username=username, token_file=token_file)
            except Exception as exc:
                raise ValueError(
                    f"run branch {job.run_branch} not found: a follow-up needs the pushed branch ({_error(exc)})"
                ) from exc
            ws.reset_to(remote)
            base_sha, last_pushed = ws.merge_base(base_head, remote), remote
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
            publisher=publisher,
            base_sha=base_sha,
            last_pushed=last_pushed,
        )
    except Exception as exc:
        error = f"workspace setup failed: {_error(exc)}"
        client.log(run_id, None, "error", error)
        client.finish_run(run_id, RunStatus.FAILED, error=error)
        return RunStatus.FAILED
    return loop.run()
