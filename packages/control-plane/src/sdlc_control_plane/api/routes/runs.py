"""Runs API: create, get, list."""

from pathlib import Path as FsPath
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import object_session

from sdlc_contract.human import RequestStatus
from sdlc_contract.states import InvalidTransition, RunStatus
from sdlc_control_plane.api.deps import SessionDep, SettingsDep
from sdlc_control_plane.api.schemas import MAX_ID, ArtifactOut, RunCreate, RunOut, StageOut
from sdlc_control_plane.core.runs import NotFound, RunService
from sdlc_control_plane.core.settings import Settings, allowed_launchers
from sdlc_control_plane.db.models import ApprovalRequest, Artifact, Run

router = APIRouter(prefix="/api/runs", tags=["runs"])
RunId = Annotated[int, Path(ge=1, le=MAX_ID)]
ArtifactName = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$")]
MAX_ARTIFACT_BYTES = 8_000_000


def choose_launcher(settings: Settings, asked: str | None) -> str:
    """The run's launcher: the one asked for if this control plane enables it (422 otherwise), else the default."""
    if asked is None:
        return settings.launcher
    if asked not in allowed_launchers(settings):
        raise HTTPException(status_code=422, detail=f"launcher {asked} is not enabled on this control plane")
    return asked


def to_run_out(run: Run) -> RunOut:
    session = object_session(run)
    pending = None
    if session is not None:
        pending = session.scalar(
            select(ApprovalRequest.id)
            .where(ApprovalRequest.run_id == run.id, ApprovalRequest.status == RequestStatus.PENDING)
            .order_by(ApprovalRequest.id.desc())
        )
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
        pr_url=run.job.work_item.pr_url,
        pending_approval_id=pending,
        request_text=run.job.request_text,
        run_branch=run.job.work_item.branch,
        repository_name=run.job.work_item.repository.name,
        job_kind=run.job.kind,
        launcher=run.launcher,
    )


@router.post("", status_code=201)
def create_run(body: RunCreate, session: SessionDep, settings: SettingsDep) -> RunOut:
    launcher = choose_launcher(settings, body.launcher)
    try:
        run = RunService(session).create_run(
            repository_id=body.repository_id,
            base_branch=body.base_branch,
            request_text=body.request_text,
            actor=settings.local_user,
            launcher=launcher,
        )
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="repository not found") from exc
    return to_run_out(run)


@router.get("/{run_id}")
def get_run(run_id: RunId, session: SessionDep) -> RunOut:
    try:
        return to_run_out(RunService(session).get_run(run_id))
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc


@router.post("/{run_id}/cancel")
def cancel_run(run_id: RunId, session: SessionDep, settings: SettingsDep) -> RunOut:
    """Cancel a queued, waiting or parked run; a worker waiting for a human sees it and stops."""
    try:
        return to_run_out(RunService(session).cancel_run(run_id, actor=settings.local_user))
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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


@router.get("/{run_id}/artifacts")
def list_artifacts(run_id: RunId, session: SessionDep) -> list[ArtifactOut]:
    try:
        RunService(session).get_run(run_id)
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc
    rows = session.scalars(select(Artifact).where(Artifact.run_id == run_id).order_by(Artifact.name, Artifact.version))
    return [ArtifactOut.model_validate(row) for row in rows]


@router.get("/{run_id}/artifacts/{name}")
def get_artifact(
    run_id: RunId,
    name: ArtifactName,
    session: SessionDep,
    settings: SettingsDep,
    version: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
) -> Response:
    """The artifact's bytes as plain text (never rendered as HTML), read only from inside the artifact directory."""
    stmt = select(Artifact).where(Artifact.run_id == run_id, Artifact.name == name)
    stmt = stmt.where(Artifact.version == version) if version else stmt.order_by(Artifact.version.desc()).limit(1)
    row = session.scalar(stmt)
    root = (settings.work_dir / "artifacts").resolve()
    path = FsPath(row.storage_ref).resolve() if row is not None else None
    if path is None or not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > MAX_ARTIFACT_BYTES:
        raise HTTPException(status_code=404, detail="artifact not found")
    return Response(
        content=path.read_bytes(),
        media_type="text/plain; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff"},
    )
