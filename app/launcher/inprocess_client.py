"""In-process ControlPlaneClient (dev): calls RunService directly, one transaction per call."""

import hashlib
import logging
import re
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.runs import RunService
from app.core.states import RunStatus, Stage
from app.core.validation import run_branch_name
from app.db.models import Artifact
from app.db.session import session_scope
from app.worker.client import JobSpec, StageReport

WORKER = "worker"
FINAL_STATUSES = frozenset({RunStatus.DONE, RunStatus.FAILED, RunStatus.ESCALATED})
ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
run_logger = logging.getLogger("app.worker.run")


class InProcessControlPlaneClient:
    def __init__(self, session_factory: sessionmaker[Session], *, artifact_dir: Path) -> None:
        self._factory = session_factory
        self._artifact_dir = artifact_dir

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
