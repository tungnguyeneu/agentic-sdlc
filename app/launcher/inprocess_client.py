"""In-process ControlPlaneClient (dev): calls RunService directly, one transaction per call."""

import logging

from sqlalchemy.orm import Session, sessionmaker

from app.core.runs import RunService
from app.core.states import RunStatus, Stage
from app.core.validation import run_branch_name
from app.db.session import session_scope
from app.worker.client import JobSpec, StageReport

WORKER = "worker"
run_logger = logging.getLogger("app.worker.run")


class InProcessControlPlaneClient:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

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
            )

    def stage_started(self, run_id: int, stage: Stage) -> None:
        with session_scope(self._factory) as s:
            RunService(s).start_stage(run_id, stage)

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        with session_scope(self._factory) as s:
            RunService(s).finish_stage(
                run_id, report.stage, passed=report.passed, summary=report.summary, checkpoint_sha=report.checkpoint_sha
            )

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        number = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
        run_logger.log(number, "run %s [%s] %s", run_id, stage or "-", text)

    def heartbeat(self, run_id: int) -> None:
        with session_scope(self._factory) as s:
            RunService(s).heartbeat(run_id)

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        with session_scope(self._factory) as s:
            RunService(s).transition(run_id, status, actor=WORKER, error=error)
