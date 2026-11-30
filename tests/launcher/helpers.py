"""Shared helpers for launcher tests."""

from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core.queue import claim_run
from app.core.runs import RunService
from app.core.settings import Settings
from app.db.models import Run
from app.db.session import session_scope
from app.launcher.inprocess import WorkerFn, default_worker_fn
from tests.workspace.gitrepo import SAMPLE_FILES, make_remote


def remote_url(tmp: Path) -> str:
    """A bare repository with the sample layout."""
    return make_remote(tmp / "remote", SAMPLE_FILES)


def real_worker(tmp: Path) -> WorkerFn:
    return default_worker_fn(Settings(_env_file=None, work_dir=tmp / "work"))


def queue_run(factory: sessionmaker[Session], url: str = "file:///r.git") -> int:
    with session_scope(factory) as s:
        svc = RunService(s)
        repo = svc.create_repository(
            name="r", url=url, stack="java", build_tool=None, autonomy_level="supervised", config={}, actor="me"
        )
        return svc.create_run(repository_id=repo.id, base_branch="main", request_text="x", actor="me").id


def claimed_run(factory: sessionmaker[Session], url: str = "file:///r.git") -> int:
    rid = queue_run(factory, url)
    with session_scope(factory) as s:
        claim_run(s, rid)
    return rid


def load(factory: sessionmaker[Session], run_id: int) -> Run:
    with session_scope(factory) as s:
        run = RunService(s).get_run(run_id)
        _ = run.stage_results, run.job.status
        return run
