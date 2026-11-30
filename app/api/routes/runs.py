"""Runs API: create, get, list."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query
from sqlalchemy import select

from app.api.deps import SessionDep, SettingsDep
from app.api.schemas import MAX_ID, RunCreate, RunOut, StageOut
from app.core.runs import NotFound, RunService
from app.core.states import RunStatus
from app.db.models import Run

router = APIRouter(prefix="/api/runs", tags=["runs"])


def to_run_out(run: Run) -> RunOut:
    return RunOut(
        id=run.id,
        job_id=run.job_id,
        work_item_id=run.job.work_item_id,
        repository_id=run.job.work_item.repository_id,
        status=RunStatus(run.status),
        current_stage=run.current_stage,
        error=run.error,
        created_at=run.created_at,
        started_at=run.started_at,
        ended_at=run.ended_at,
        stages=[StageOut.model_validate(r) for r in run.stage_results],
    )


@router.post("", status_code=201)
def create_run(body: RunCreate, session: SessionDep, settings: SettingsDep) -> RunOut:
    try:
        run = RunService(session).create_run(
            repository_id=body.repository_id,
            base_branch=body.base_branch,
            request_text=body.request_text,
            actor=settings.local_user,
        )
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="repository not found") from exc
    return to_run_out(run)


@router.get("/{run_id}")
def get_run(run_id: Annotated[int, Path(ge=1, le=MAX_ID)], session: SessionDep) -> RunOut:
    try:
        return to_run_out(RunService(session).get_run(run_id))
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc


@router.get("")
def list_runs(
    session: SessionDep,
    status: RunStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[RunOut]:
    stmt = select(Run).order_by(Run.created_at.desc(), Run.id.desc()).limit(limit)
    if status is not None:
        stmt = stmt.where(Run.status == status)
    return [to_run_out(run) for run in session.scalars(stmt)]
