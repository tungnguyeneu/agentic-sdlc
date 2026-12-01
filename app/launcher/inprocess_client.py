"""In-process ControlPlaneClient (dev): calls RunService directly, one transaction per call."""

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.approvals import ApprovalService
from app.core.mailbox_service import MailboxService
from app.core.queue import WorkItemBusy, claim_run
from app.core.runs import RunService
from app.db.models import Artifact, Job, LogLine, Run
from app.db.session import session_scope
from app.scm.base import ScmClient
from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.clock import utcnow
from sdlc_contract.errors import RunEnded
from sdlc_contract.human import HumanReply, HumanRequest, RequestStatus
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.states import TERMINAL, InvalidTransition, RunStatus, Stage
from sdlc_contract.validation import run_branch_name

WORKER = "worker"
FINAL_STATUSES = frozenset({RunStatus.DONE, RunStatus.FAILED, RunStatus.ESCALATED, RunStatus.CANCELLED})
ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
REPLY_POLL_S = 0.5
MAX_LOG_TEXT = 4000
MAX_PR_BODY_CHARS = 60_000
MAX_PREVIOUS_CHARS = 20_000  # earlier jobs' text in a follow-up's prompts
MAX_REVIEW_BYTES = 1_000_000
JOB_SEPARATOR = "\n\n---\n\n"
_CUT = "\n\n[earlier text cut]\n"
run_logger = logging.getLogger("app.worker.run")


def on_git_host(repo_url: str, base_url: str) -> bool:
    """Whether the repository lives on the configured Git host (same scheme, host and port, under its path)."""
    repo, base = urlsplit(repo_url), urlsplit(base_url)
    prefix = base.path.rstrip("/") + "/"
    return (
        bool(base.netloc) and (repo.scheme, repo.netloc) == (base.scheme, base.netloc) and repo.path.startswith(prefix)
    )


def compose_pr_body(sections: list[tuple[int, str, str]], limit: int = MAX_PR_BODY_CHARS) -> str:
    """The PR body from each job's section `(number, kind, text)`, in job order. One job: its text as is. Several:
    `# Job <n> (<kind>)` sections joined by a rule. Over `limit`, the oldest sections are cut first."""
    if len(sections) == 1:
        return sections[0][2][:limit]
    parts = [f"# Job {n} ({kind})\n\n{text}" for n, kind, text in sections]
    kept: list[str] = []
    budget = limit
    for part in reversed(parts):
        sep = len(JOB_SEPARATOR) if kept else 0
        if len(part) + sep <= budget:
            kept.append(part)
            budget -= len(part) + sep
            continue
        room = budget - sep - len(_CUT)
        if room > 0:
            kept.append(part[:room] + _CUT)
        break
    return JOB_SEPARATOR.join(reversed(kept))


def _check_live(s: Session, run_id: int) -> None:
    """Like the internal API's token check: a worker whose run has ended (swept INTERRUPTED, cancelled) stops."""
    status = RunStatus(RunService(s).get_run(run_id).status)
    if status in TERMINAL:
        raise RunEnded(status, f"run {run_id} has ended: {status.value}")


class InProcessControlPlaneClient:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        artifact_dir: Path,
        approval_expiry: timedelta = timedelta(hours=24),
        scm: Callable[[], ScmClient | None] = lambda: None,
        git_base_url: str = "",
        stop: threading.Event | None = None,
    ) -> None:
        self._factory = session_factory
        self._artifact_dir = artifact_dir
        self._approval_expiry = approval_expiry
        self._scm = scm
        self._git_base_url = git_base_url
        self._stop = stop or threading.Event()  # set when the control plane shuts down: waiting workers end

    def get_job(self, run_id: int) -> JobSpec:
        with session_scope(self._factory) as s:
            run = RunService(s).get_run(run_id)
            job = run.job
            work_item = job.work_item
            return JobSpec(
                run_id=run.id,
                job_id=job.id,
                work_item_id=work_item.id,
                repository_url=work_item.repository.url,
                base_branch=work_item.base_branch,
                run_branch=work_item.branch or run_branch_name(work_item.id),
                request_text=job.request_text,
                entry_stage=Stage(job.entry_stage),
                config=dict(work_item.repository.config),
                stack=work_item.repository.stack,
                build_tool=work_item.repository.build_tool,
                autonomy=work_item.repository.autonomy_level,
                kind=job.kind,
                previous=self._previous(s, job),
            )

    def stage_started(self, run_id: int, stage: Stage) -> None:
        with session_scope(self._factory) as s:
            RunService(s).start_stage(run_id, stage)

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        with session_scope(self._factory) as s:
            RunService(s).finish_stage(
                run_id,
                report.stage,
                passed=report.passed,
                summary=report.summary,
                checkpoint_sha=report.checkpoint_sha,
                input_tokens=report.input_tokens,
                output_tokens=report.output_tokens,
                cost_usd=report.cost_usd,
            )

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        number = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
        run_logger.log(number, "run %s [%s] %s", run_id, stage or "-", text)
        with session_scope(self._factory) as s:
            s.add(
                LogLine(
                    run_id=run_id,
                    stage=stage.value if stage else None,
                    level=level.lower()[:16],
                    text=text[:MAX_LOG_TEXT],
                    ts=utcnow(),
                )
            )

    def heartbeat(self, run_id: int) -> None:
        with session_scope(self._factory) as s:
            _check_live(s, run_id)
            RunService(s).heartbeat(run_id)

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        """Writes `<artifact_dir>/<run_id>/<name>` for version 1 and `<run_id>/v<N>/<name>` after that (never inside
        the repository), records it and returns the version."""
        if not ARTIFACT_NAME.match(name) or name.startswith("."):
            raise ValueError(f"invalid artifact name: {name!r}")
        with session_scope(self._factory) as s:
            RunService(s).get_run(run_id)
            latest = s.scalar(
                select(func.max(Artifact.version)).where(Artifact.run_id == run_id, Artifact.name == name)
            )
            version = (latest or 0) + 1
            run_dir = self._artifact_dir / str(run_id)
            path = run_dir / name if version == 1 else run_dir / f"v{version}" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            s.add(
                Artifact(
                    run_id=run_id,
                    name=name,
                    version=version,
                    storage_ref=str(path),
                    sha256=hashlib.sha256(content).hexdigest(),
                )
            )
            return version

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        if status not in FINAL_STATUSES:
            raise ValueError(f"a worker may only finish a run as DONE, FAILED or ESCALATED, not {status}")
        with session_scope(self._factory) as s:
            RunService(s).transition(run_id, status, actor=WORKER, error=error)

    def request_human(self, run_id: int, request: HumanRequest) -> int:
        with session_scope(self._factory) as s:
            return ApprovalService(s).create(run_id, request, expires_in=self._approval_expiry, actor=WORKER).id

    def human_reply(self, run_id: int, request_id: int, *, wait_s: float) -> HumanReply:
        deadline = time.monotonic() + wait_s
        while True:
            with session_scope(self._factory) as s:
                reply = ApprovalService(s).reply(run_id, request_id)
            remaining = deadline - time.monotonic()
            if reply.status is not RequestStatus.PENDING or remaining <= 0:
                return reply
            if self._stop.wait(min(REPLY_POLL_S, remaining)):
                # The run keeps waiting in the database; the next startup marks it INTERRUPTED.
                raise RunEnded(RunStatus.INTERRUPTED, "control plane stopping")

    def open_pr(self, run_id: int, *, title: str, body: str) -> str | None:
        scm = self._scm()
        if scm is None:
            return None
        job = self.get_job(run_id)
        if not on_git_host(job.repository_url, self._git_base_url):
            # Never send the API token to another host. Like a missing token: the branch is pushed, no PR is opened.
            run_logger.warning("run %s: repository is not on the configured Git host; no PR opened", run_id)
            return None
        with session_scope(self._factory) as s:
            this = RunService(s).get_run(run_id).job
            this.pr_title = title[:200]
            this.pr_section = body
            jobs = list(s.scalars(select(Job).where(Job.work_item_id == this.work_item_id).order_by(Job.id)))
            for earlier in jobs:
                if earlier is not this and earlier.pr_section is None and earlier.status == RunStatus.DONE:
                    self._recover_section(s, earlier)
            title = next((j.pr_title for j in jobs if j.pr_title), title)  # the first job's title stays
            body = compose_pr_body(
                [(n, j.kind, j.pr_section) for n, j in enumerate(jobs, 1) if j.pr_section is not None]
            )
        try:
            pr = scm.create_or_update_pr(
                job.repository_url, head=job.run_branch, base=job.base_branch, title=title, body=body
            )
        finally:
            close = getattr(scm, "close", None)
            if callable(close):
                close()
        with session_scope(self._factory) as s:
            RunService(s).record_pr(run_id, number=pr.number, url=pr.url, actor=WORKER)
        return pr.url

    def _previous(self, s: Session, job: Job) -> str:
        """The earlier DONE jobs of the work item, oldest first: request, PR text and the latest review findings.
        Capped at MAX_PREVIOUS_CHARS; the oldest text is cut first."""
        earlier = s.scalars(
            select(Job)
            .where(Job.work_item_id == job.work_item_id, Job.id < job.id, Job.status == RunStatus.DONE)
            .order_by(Job.id)
        )
        ids = s.scalars(select(Job.id).where(Job.work_item_id == job.work_item_id).order_by(Job.id))
        numbers = {job_id: n for n, job_id in enumerate(ids, 1)}
        parts = []
        for j in earlier:
            part = f"## Job {numbers[j.id]} ({j.kind})\n\n### Request\n\n{j.request_text.strip()}\n"
            if j.pr_section:
                part += f"\n### Pull request text\n\n{j.pr_section.strip()}\n"
            findings = self._review_findings(s, j)
            if findings:
                part += f"\n### Review findings\n\n{findings}"
            parts.append(part)
        text = "\n".join(parts)
        if len(text) > MAX_PREVIOUS_CHARS:
            text = _CUT.lstrip() + text[len(text) - MAX_PREVIOUS_CHARS :]
        return text

    def _review_findings(self, s: Session, job: Job) -> str:
        """`- <severity> <file>:<line>: <title>. <detail>` per finding of the job's latest review report."""
        artifact = s.scalar(
            select(Artifact)
            .join(Run, Artifact.run_id == Run.id)
            .where(Run.job_id == job.id, Artifact.name.like("review-%.json"))
            .order_by(Artifact.created_at.desc(), Artifact.id.desc())
            .limit(1)
        )
        data = self._read_artifact(artifact, MAX_REVIEW_BYTES) if artifact is not None else None
        try:
            report = json.loads(data) if data is not None else None
        except ValueError:
            return ""
        findings = report.get("findings") if isinstance(report, dict) else None
        if not isinstance(findings, list):
            return ""
        lines = []
        for f in findings:
            if not isinstance(f, dict):
                continue
            where = f"{f.get('file', '')}:{f.get('line')}" if f.get("line") is not None else str(f.get("file", ""))
            detail = str(f.get("detail", "")).strip()
            lines.append(
                f"- {f.get('severity', '')} {where}: {f.get('title', '')}." + (f" {detail}" if detail else "") + "\n"
            )
        return "".join(lines)

    def _read_artifact(self, artifact: Artifact, limit: int) -> bytes | None:
        """An artifact's bytes (at most `limit`), only from inside the artifact directory."""
        path = Path(artifact.storage_ref).resolve()
        if not path.is_relative_to(self._artifact_dir.resolve()) or not path.is_file():
            return None
        with path.open("rb") as f:
            return f.read(limit)

    def _recover_section(self, s: Session, job: Job) -> None:
        """A job that finished before PR sections were stored (M9): its section is the latest pr.md it wrote."""
        artifact = s.scalar(
            select(Artifact)
            .join(Run, Artifact.run_id == Run.id)
            .where(Run.job_id == job.id, Artifact.name == "pr.md")
            .order_by(Artifact.created_at.desc(), Artifact.id.desc())
            .limit(1)
        )
        data = self._read_artifact(artifact, MAX_PR_BODY_CHARS * 4) if artifact is not None else None
        if data is None:
            return
        text = data.decode("utf-8", errors="replace")
        heading, _, body = text.partition("\n\n")
        if heading.startswith("# "):
            job.pr_title = job.pr_title or heading[2:].strip()[:200]
            job.pr_section = body
        else:
            job.pr_section = text

    def messages(self, run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        deadline = time.monotonic() + wait_s
        while True:
            with session_scope(self._factory) as s:
                _check_live(s, run_id)
                delivered = [MailboxService.to_mail(m) for m in MailboxService(s).deliver(run_id, types)]
            remaining = deadline - time.monotonic()
            if delivered or remaining <= 0:
                return delivered
            if self._stop.wait(min(REPLY_POLL_S, remaining)):
                raise RunEnded(RunStatus.INTERRUPTED, "control plane stopping")

    def settle_message(self, run_id: int, message_id: int, *, applied: bool, note: str) -> None:
        with session_scope(self._factory) as s:
            MailboxService(s).settle(run_id, message_id, applied=applied, note=note)

    def set_paused(self, run_id: int, paused: bool) -> None:
        with session_scope(self._factory) as s:
            RunService(s).transition(run_id, RunStatus.PAUSED if paused else RunStatus.RUNNING, actor=WORKER)

    def next_run(self, run_id: int, *, wait_s: float) -> int | None:
        """Claims (with `claim_run`, one writer per branch) the oldest QUEUED run of this DONE run's work item and
        moves the run token to it. Never a run of another work item."""
        deadline = time.monotonic() + wait_s
        while True:
            with session_scope(self._factory) as s:
                claimed = self._claim_next(s, run_id)
            remaining = deadline - time.monotonic()
            if claimed is not None or remaining <= 0:
                return claimed
            if self._stop.wait(min(REPLY_POLL_S, remaining)):
                return None  # the control plane stops: the idle worker simply ends

    def _claim_next(self, s: Session, run_id: int) -> int | None:
        done = RunService(s).get_run(run_id)
        if done.status != RunStatus.DONE:
            raise ValueError(f"run {run_id} is {done.status}: only a DONE run's worker takes the next job")
        candidate = s.scalar(
            select(Run.id)
            .join(Job, Run.job_id == Job.id)
            .where(Job.work_item_id == done.job.work_item_id, Run.status == RunStatus.QUEUED)
            .order_by(Run.created_at, Run.id)
            .limit(1)
        )
        if candidate is None:
            return None
        try:
            with s.begin_nested():
                run = claim_run(s, candidate)
        except (WorkItemBusy, InvalidTransition):
            return None  # the dispatcher (or another worker) took it
        run.worker_token_hash, done.worker_token_hash = done.worker_token_hash, None
        s.flush()
        return run.id
