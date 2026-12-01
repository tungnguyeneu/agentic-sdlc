"""Repositories API."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from sdlc_contract.repo_config import InvalidRepoConfig
from sdlc_control_plane.api.deps import SessionDep, SettingsDep
from sdlc_control_plane.api.schemas import MAX_ID, RepositoryCreate, RepositoryOut, RepositoryUpdate
from sdlc_control_plane.core.runs import DuplicateRepository, NotFound, RunService
from sdlc_control_plane.db.models import Repository

router = APIRouter(prefix="/api/repositories", tags=["repositories"])


@router.post("", status_code=201)
def create_repository(body: RepositoryCreate, session: SessionDep, settings: SettingsDep) -> RepositoryOut:
    try:
        repo = RunService(session).create_repository(**body.model_dump(), actor=settings.local_user)
    except (DuplicateRepository, IntegrityError) as exc:
        raise HTTPException(status_code=409, detail="repository URL already registered") from exc
    return RepositoryOut.model_validate(repo)


RepoId = Annotated[int, Path(ge=1, le=MAX_ID)]


@router.get("")
def list_repositories(session: SessionDep) -> list[RepositoryOut]:
    return [RepositoryOut.model_validate(r) for r in session.scalars(select(Repository).order_by(Repository.id))]


@router.get("/{repo_id}")
def get_repository(repo_id: RepoId, session: SessionDep) -> RepositoryOut:
    try:
        return RepositoryOut.model_validate(RunService(session).get_repository(repo_id))
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="repository not found") from exc


@router.patch("/{repo_id}")
def update_repository(
    repo_id: RepoId, body: RepositoryUpdate, session: SessionDep, settings: SettingsDep
) -> RepositoryOut:
    changes = body.model_dump(exclude_unset=True)
    for name in ("autonomy_level", "config"):  # null means "leave as is"; a null build_tool means "detect"
        if changes.get(name, 0) is None:
            del changes[name]
    try:
        repo = RunService(session).update_repository(repo_id, changes=changes, actor=settings.local_user)
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="repository not found") from exc
    except InvalidRepoConfig as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RepositoryOut.model_validate(repo)
