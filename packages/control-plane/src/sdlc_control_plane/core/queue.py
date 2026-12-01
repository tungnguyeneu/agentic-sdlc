"""Run queue on Postgres (`FOR UPDATE SKIP LOCKED`) and recovery of interrupted runs (architecture §7, §10).

On SQLite (unit tests) FOR UPDATE is ignored; concurrency is tested on Postgres.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, aliased

from sdlc_contract.clock import utcnow
from sdlc_contract.states import ACTIVE, RunStatus
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.models import Job, Run, WorkItem

SYSTEM = "system"


class WorkItemBusy(Exception):
    """The run's work item already has an ACTIVE run (one writer per branch)."""


def _busy(work_item_id: object, exclude_run_id: int | None = None) -> Any:
    other_run = aliased(Run)
    other_job = aliased(Job)
    return exists(
        select(other_run.id)
        .join(other_job, other_run.job_id == other_job.id)
        .where(
            other_job.work_item_id == work_item_id,
            other_run.status.in_(list(ACTIVE)),
            other_run.id != (exclude_run_id or 0),
        )
    )


def claim_next_run(session: Session, *, clock: Callable[[], datetime] = utcnow) -> Run | None:
    """Claim the oldest QUEUED run whose work item has no ACTIVE run (one writer per branch).

    The work item row is locked too, so a concurrent claimer skips a work item that is being claimed.
    """
    stmt = (
        select(Run.id)
        .join(Job, Run.job_id == Job.id)
        .join(WorkItem, Job.work_item_id == WorkItem.id)
        .where(Run.status == RunStatus.QUEUED, ~_busy(WorkItem.id))
        .order_by(Run.created_at, Run.id)
        .limit(1)
        .with_for_update(skip_locked=True, of=[Run, WorkItem])
    )
    run_id = session.scalar(stmt)
    if run_id is None:
        return None
    return _start(session, run_id, clock)


def claim_run(session: Session, run_id: int, *, clock: Callable[[], datetime] = utcnow) -> Run:
    """Claim one specific run. Raises InvalidTransition if it is not QUEUED, WorkItemBusy if its work item is active."""
    work_item_id = session.scalar(select(Job.work_item_id).join(Run, Run.job_id == Job.id).where(Run.id == run_id))
    if work_item_id is not None:
        session.scalar(select(WorkItem.id).where(WorkItem.id == work_item_id).with_for_update())
        if session.scalar(select(_busy(work_item_id, exclude_run_id=run_id))):
            raise WorkItemBusy(f"work item {work_item_id} already has an active run")
    return _start(session, run_id, clock)


def _start(session: Session, run_id: int, clock: Callable[[], datetime]) -> Run:
    run = RunService(session, clock=clock).transition(run_id, RunStatus.RUNNING, actor=SYSTEM)
    run.heartbeat_at = clock()
    session.flush()
    return run


# Active runs have a live worker, also while they wait for a human (ESCALATED included since M6: the worker waits in
# wait_for_human()). A restart or a lost heartbeat interrupts them.
_RECOVERABLE = sorted(ACTIVE)


def recover_on_startup(session: Session) -> list[int]:
    """In-process workers die with the control plane: every run a worker may hold becomes INTERRUPTED."""
    ids = list(session.scalars(select(Run.id).where(Run.status.in_(_RECOVERABLE)).order_by(Run.id)))
    return _interrupt(session, ids, "control plane restarted")


def recover_stale(session: Session, *, now: datetime, stale_after: timedelta) -> list[int]:
    """Runs a worker may hold, without a heartbeat for `stale_after`, become INTERRUPTED."""
    last_seen = func.coalesce(Run.heartbeat_at, Run.started_at)
    ids = list(
        session.scalars(
            select(Run.id).where(Run.status.in_(_RECOVERABLE), last_seen < now - stale_after).order_by(Run.id)
        )
    )
    return _interrupt(session, ids, "heartbeat lost")


def _interrupt(session: Session, ids: list[int], error: str) -> list[int]:
    service = RunService(session)
    for run_id in ids:
        service.transition(run_id, RunStatus.INTERRUPTED, actor=SYSTEM, error=error)
    return ids
