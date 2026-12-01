"""RunService: the one place that changes run status (architecture §10).

Services flush and never commit; callers own the transaction (session_scope or the API session dependency).
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AuditEvent, Job, Message, Repository, Run, StageResult, WorkItem
from sdlc_contract.clock import utcnow
from sdlc_contract.repo_config import load_repo_config
from sdlc_contract.states import (
    TERMINAL,
    InvalidTransition,
    JobKind,
    RunStatus,
    Stage,
    StageStatus,
    check_transition,
)
from sdlc_contract.validation import run_branch_name

CONTROL_MESSAGES = ("pause", "resume", "cancel")  # mailbox types that act on the active run only


class NotFound(Exception):
    pass


class DuplicateRepository(Exception):
    pass


class JobQueued(Exception):
    """The work item already has a queued job: one queued follow-up at a time."""


# Where a follow-up job may start: the stages that change the plan, the tests or the code.
FOLLOW_UP_ENTRY = frozenset({Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT})


class InvalidToken(Exception):
    """A worker call without a valid run-scoped token for that run."""


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# A run may be cancelled while no worker is changing it: queued, waiting for a human, or parked.
CANCELLABLE = frozenset(
    {
        RunStatus.QUEUED,
        RunStatus.AWAITING_APPROVAL,
        RunStatus.AWAITING_INPUT,
        RunStatus.ESCALATED,
        RunStatus.PARKED,
    }
)


class RunService:
    def __init__(self, session: Session, clock: Callable[[], datetime] = utcnow) -> None:
        self.session = session
        self.clock = clock

    def create_repository(
        self,
        *,
        name: str,
        url: str,
        stack: str,
        build_tool: str | None,
        autonomy_level: str,
        config: dict[str, Any],
        actor: str,
    ) -> Repository:
        if self.session.scalar(select(Repository.id).where(Repository.url == url)) is not None:
            raise DuplicateRepository(url)
        repo = Repository(
            name=name,
            url=url,
            stack=stack,
            build_tool=build_tool,
            autonomy_level=autonomy_level,
            config=config,
            created_at=self.clock(),
        )
        self.session.add(repo)
        self.session.flush()
        self._audit(actor, "repository.created", f"repository:{repo.id}", {"url": url})
        return repo

    def get_repository(self, repo_id: int) -> Repository:
        repo = self.session.get(Repository, repo_id)
        if repo is None:
            raise NotFound(f"repository {repo_id}")
        return repo

    def update_repository(self, repo_id: int, *, changes: Mapping[str, Any], actor: str) -> Repository:
        """`changes` may set autonomy_level, build_tool and config; the config is validated (InvalidRepoConfig)."""
        repo = self.get_repository(repo_id)
        if "config" in changes:
            load_repo_config(changes["config"])
            repo.config = dict(changes["config"])
        for name in ("autonomy_level", "build_tool"):
            if name in changes:
                setattr(repo, name, changes[name])
        self.session.flush()
        self._audit(actor, "repository.updated", f"repository:{repo.id}", {"fields": sorted(changes)})
        return repo

    def cancel_run(self, run_id: int, *, actor: str) -> Run:
        run = self.get_run(run_id, lock=True)
        current = RunStatus(run.status)
        if current not in CANCELLABLE:
            raise InvalidTransition(current, RunStatus.CANCELLED)
        return self.transition(run_id, RunStatus.CANCELLED, actor=actor, error=f"cancelled by {actor}")

    def create_run(self, *, repository_id: int, base_branch: str, request_text: str, actor: str) -> Run:
        repo = self.session.get(Repository, repository_id)
        if repo is None:
            raise NotFound(f"repository {repository_id}")
        now = self.clock()
        work_item = WorkItem(repository=repo, base_branch=base_branch, created_at=now)
        job = Job(
            work_item=work_item,
            kind=JobKind.INITIAL,
            request_text=request_text,
            entry_stage=Stage.PLAN,
            status=RunStatus.QUEUED,
            created_at=now,
        )
        run = Run(job=job, status=RunStatus.QUEUED, created_at=now)
        self.session.add_all([work_item, job, run])
        self.session.flush()
        work_item.branch = run_branch_name(work_item.id)
        self._audit(actor, "run.created", f"run:{run.id}", {"repository_id": repository_id})
        return run

    def create_follow_up(
        self, work_item_id: int, *, request_text: str, entry_stage: Stage = Stage.PLAN, actor: str
    ) -> Run:
        """A follow-up job on an existing work item: a QUEUED run that continues the work item's branch and PR."""
        if entry_stage not in FOLLOW_UP_ENTRY:
            raise ValueError(f"a follow-up starts at plan, tests or implement, not {entry_stage}")
        work_item = self.session.scalar(select(WorkItem).where(WorkItem.id == work_item_id).with_for_update())
        if work_item is None:
            raise NotFound(f"work item {work_item_id}")
        queued = self.session.scalar(
            select(Job.id).where(Job.work_item_id == work_item_id, Job.status == RunStatus.QUEUED).limit(1)
        )
        if queued is not None:
            raise JobQueued(f"work item {work_item_id} already has a queued job ({queued})")
        now = self.clock()
        job = Job(
            work_item=work_item,
            kind=JobKind.FOLLOW_UP,
            request_text=request_text,
            entry_stage=Stage(entry_stage),
            status=RunStatus.QUEUED,
            created_at=now,
        )
        run = Run(job=job, status=RunStatus.QUEUED, created_at=now)
        self.session.add_all([job, run])
        self.session.flush()
        self._audit(actor, "job.created", f"run:{run.id}", {"work_item_id": work_item_id, "job_id": job.id})
        return run

    def get_run(self, run_id: int, *, lock: bool = False) -> Run:
        stmt = select(Run).where(Run.id == run_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        run = self.session.scalar(stmt)
        if run is None:
            raise NotFound(f"run {run_id}")
        return run

    def transition(self, run_id: int, target: RunStatus, *, actor: str, error: str | None = None) -> Run:
        run = self.get_run(run_id, lock=True)
        current = RunStatus(run.status)
        check_transition(current, target)
        now = self.clock()
        run.status = target
        if target is RunStatus.RUNNING and run.started_at is None:
            run.started_at = now
        if target in TERMINAL:
            run.ended_at = now
            run.current_stage = None
            for result in run.stage_results:
                if result.status == StageStatus.RUNNING:
                    result.status = StageStatus.FAILED
                    result.ended_at = now
                    result.summary = result.summary or f"run ended: {target.value}"
        if error is not None:
            run.error = error
        if target in TERMINAL:
            self._settle_left_messages(run, target, now)
        run.job.status = target
        self._audit(actor, "run.transition", f"run:{run.id}", {"from": current.value, "to": target.value})
        self.session.flush()
        return run

    def start_stage(self, run_id: int, stage: Stage) -> StageResult:
        run = self.get_run(run_id, lock=True)
        if run.status != RunStatus.RUNNING:
            raise InvalidTransition(RunStatus(run.status), RunStatus.RUNNING)
        previous = self.session.scalar(
            select(func.count())
            .select_from(StageResult)
            .where(StageResult.run_id == run_id, StageResult.stage == stage)
        )
        result = StageResult(
            run=run,
            stage=stage,
            attempt=(previous or 0) + 1,
            status=StageStatus.RUNNING,
            started_at=self.clock(),
        )
        run.current_stage = stage
        self.session.add(result)
        self.session.flush()
        return result

    def finish_stage(
        self,
        run_id: int,
        stage: Stage,
        *,
        passed: bool,
        summary: str | None,
        checkpoint_sha: str | None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cost_usd: float | None = None,
    ) -> StageResult:
        result = self.session.scalar(
            select(StageResult)
            .where(
                StageResult.run_id == run_id,
                StageResult.stage == stage,
                StageResult.status == StageStatus.RUNNING,
            )
            .order_by(StageResult.attempt.desc())
        )
        if result is None:
            raise ValueError(f"stage {stage} of run {run_id} is not running")
        result.status = StageStatus.PASSED if passed else StageStatus.FAILED
        result.summary = summary
        result.checkpoint_sha = checkpoint_sha
        result.input_tokens = input_tokens
        result.output_tokens = output_tokens
        result.cost_usd = None if cost_usd is None else Decimal(str(cost_usd))
        result.ended_at = self.clock()
        self.session.flush()
        return result

    def record_pr(self, run_id: int, *, number: int, url: str, actor: str) -> None:
        """The PR for the run's branch is open: remember it on the work item and move the run to PR_OPEN."""
        work_item = self.get_run(run_id).job.work_item
        work_item.pr_id = str(number)
        work_item.pr_url = url
        self.transition(run_id, RunStatus.PR_OPEN, actor=actor)
        self._audit(actor, "pr.opened", f"run:{run_id}", {"run_id": run_id, "number": number, "url": url})

    def issue_worker_token(self, run_id: int) -> str:
        """A fresh run-scoped token for the run's worker; only its sha256 is stored."""
        token = secrets.token_urlsafe(32)
        self.get_run(run_id).worker_token_hash = _token_hash(token)
        self.session.flush()
        return token

    def check_worker_token(
        self,
        run_id: int,
        token: str,
        *,
        ended_ok: frozenset[RunStatus] = frozenset(),
        ended_within: timedelta | None = None,
    ) -> Run:
        """The run, if `token` is its worker's token and the run has not ended, or ended in one of `ended_ok` less
        than `ended_within` ago."""
        run = self.session.get(Run, run_id)
        if (
            run is None
            or not run.worker_token_hash
            or not hmac.compare_digest(run.worker_token_hash, _token_hash(token))
        ):
            raise InvalidToken(f"run {run_id}")
        status = RunStatus(run.status)
        if status in TERMINAL:
            ended = run.ended_at
            if ended is not None and ended.tzinfo is None:
                ended = ended.replace(tzinfo=UTC)  # SQLite returns naive timestamps
            recent = ended_within is not None and ended is not None and self.clock() - ended < ended_within
            if status not in ended_ok or not recent:
                raise InvalidTransition(status, status)
        return run

    def replayed_claim(self, run_id: int, token: str) -> int | None:
        """For a repeated `/next` whose reply was lost: the run of the DONE run `run_id`'s work item that now holds
        `token`, while that run has not started a stage. Else None."""
        done = self.session.get(Run, run_id)
        if done is None or done.status != RunStatus.DONE or done.worker_token_hash:
            return None
        claimed = self.session.scalar(
            select(Run)
            .join(Job, Run.job_id == Job.id)
            .where(
                Job.work_item_id == done.job.work_item_id,
                Run.worker_token_hash == _token_hash(token),
                Run.status == RunStatus.RUNNING,
            )
        )
        if claimed is None or claimed.stage_results:
            return None
        return claimed.id

    def heartbeat(self, run_id: int) -> None:
        self.get_run(run_id).heartbeat_at = self.clock()
        self.session.flush()

    def _settle_left_messages(self, run: Run, target: RunStatus, now: datetime) -> None:
        """Whatever way a run ends (worker, sweep, crash, API), no mailbox message stays half-handled: the messages
        it holds are rejected, and so are pending pause/resume/cancel messages, which only act on an active run.
        Pending info and instruction messages wait for the next run of the work item."""
        held = self.session.scalars(select(Message).where(Message.run_id == run.id, Message.status == "delivered"))
        control = self.session.scalars(
            select(Message).where(
                Message.work_item_id == run.job.work_item_id,
                Message.status == "pending",
                Message.type.in_(CONTROL_MESSAGES),
            )
        )
        for message, note in [
            *((m, f"the run ended ({target.value}) before applying it") for m in held),
            *((m, "no run was active to apply it") for m in control),
        ]:
            message.status = "rejected"
            message.note = note
            message.settled_at = now
            self._audit("system", "message.rejected", f"message:{message.id}", {"run_id": run.id, "note": note})

    def _audit(self, actor: str, action: str, target: str, payload: dict[str, Any]) -> None:
        self.session.add(AuditEvent(actor=actor, action=action, target=target, payload=payload, ts=self.clock()))
