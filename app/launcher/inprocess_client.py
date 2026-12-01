"""In-process ControlPlaneClient (dev): calls RunService directly, one transaction per call."""

import hashlib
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
from app.core.clock import utcnow
from app.core.human import HumanReply, HumanRequest, RequestStatus
from app.core.runs import RunService
from app.core.states import RunStatus, Stage
from app.core.validation import run_branch_name
from app.db.models import Artifact, LogLine
from app.db.session import session_scope
from app.scm.base import ScmClient
from app.worker.client import JobSpec, StageReport
from app.worker.human import RunEnded

WORKER = "worker"
FINAL_STATUSES = frozenset({RunStatus.DONE, RunStatus.FAILED, RunStatus.ESCALATED})
ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
REPLY_POLL_S = 0.5
MAX_LOG_TEXT = 4000
run_logger = logging.getLogger("app.worker.run")


def on_git_host(repo_url: str, base_url: str) -> bool:
    """Whether the repository lives on the configured Git host (same scheme, host and port, under its path)."""
    repo, base = urlsplit(repo_url), urlsplit(base_url)
    prefix = base.path.rstrip("/") + "/"
    return (
        bool(base.netloc) and (repo.scheme, repo.netloc) == (base.scheme, base.netloc) and repo.path.startswith(prefix)
    )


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
