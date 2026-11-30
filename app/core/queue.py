"""Run queue on Postgres (`FOR UPDATE SKIP LOCKED`) and recovery of interrupted runs (architecture §7, §10).

On SQLite (unit tests) FOR UPDATE is ignored; concurrency is tested on Postgres.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, aliased

from app.core.clock import utcnow
from app.core.runs import RunService
from app.core.states import ACTIVE, RunStatus
from app.db.models import Job, Run

SYSTEM = "system"


def claim_next_run(session: Session, *, clock: Callable[[], datetime] = utcnow) -> Run | None:
    """Claim the oldest QUEUED run whose work item has no ACTIVE run (one writer per branch)."""
    job = aliased(Job)
    other_run = aliased(Run)
    other_job = aliased(Job)
    busy = exists(
        select(other_run.id)
        .join(other_job, other_run.job_id == other_job.id)
        .where(other_job.work_item_id == job.work_item_id, other_run.status.in_(list(ACTIVE)))
    )
    stmt = (
        select(Run.id)
        .join(job, Run.job_id == job.id)
        .where(Run.status == RunStatus.QUEUED, ~busy)
        .order_by(Run.created_at, Run.id)
        .limit(1)
        .with_for_update(skip_locked=True, of=Run)
    )
    run_id = session.scalar(stmt)
    if run_id is None:
        return None
    return _start(session, run_id, clock)


def claim_run(session: Session, run_id: int, *, clock: Callable[[], datetime] = utcnow) -> Run:
    """Claim one specific run. Raises InvalidTransition if it is not QUEUED."""
    return _start(session, run_id, clock)


def _start(session: Session, run_id: int, clock: Callable[[], datetime]) -> Run:
    run = RunService(session, clock=clock).transition(run_id, RunStatus.RUNNING, actor=SYSTEM)
    run.heartbeat_at = clock()
    session.flush()
    return run


def recover_on_startup(session: Session) -> list[int]:
    """In-process workers die with the control plane: every ACTIVE run becomes INTERRUPTED."""
    ids = list(session.scalars(select(Run.id).where(Run.status.in_(list(ACTIVE))).order_by(Run.id)))
    return _interrupt(session, ids, "control plane restarted")


def recover_stale(session: Session, *, now: datetime, stale_after: timedelta) -> list[int]:
    """ACTIVE runs without a heartbeat for `stale_after` become INTERRUPTED."""
    last_seen = func.coalesce(Run.heartbeat_at, Run.started_at)
    ids = list(
        session.scalars(
            select(Run.id).where(Run.status.in_(list(ACTIVE)), last_seen < now - stale_after).order_by(Run.id)
        )
    )
    return _interrupt(session, ids, "heartbeat lost")


def _interrupt(session: Session, ids: list[int], error: str) -> list[int]:
    service = RunService(session)
    for run_id in ids:
        service.transition(run_id, RunStatus.INTERRUPTED, actor=SYSTEM, error=error)
    return ids
