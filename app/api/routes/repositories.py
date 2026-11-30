"""Repositories API."""

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import IntegrityError

from app.api.deps import SessionDep, SettingsDep
from app.api.schemas import RepositoryCreate, RepositoryOut
from app.core.runs import DuplicateRepository, RunService

router = APIRouter(prefix="/api/repositories", tags=["repositories"])


@router.post("", status_code=201)
def create_repository(body: RepositoryCreate, session: SessionDep, settings: SettingsDep) -> RepositoryOut:
    try:
        repo = RunService(session).create_repository(**body.model_dump(), actor=settings.local_user)
    except (DuplicateRepository, IntegrityError) as exc:
        raise HTTPException(status_code=409, detail="repository URL already registered") from exc
    return RepositoryOut.model_validate(repo)
