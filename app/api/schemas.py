"""Public API schemas."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.states import RunStatus

MAX_ID = 2**31 - 1
DbId = Annotated[int, Field(ge=1, le=MAX_ID)]


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


# Postgres text columns reject NUL; refuse it at the edge instead of failing with a 500.
Text = Annotated[str, AfterValidator(_no_nul)]

# Starts without "-" so it can never be read as a git option; M2 adds full ref-name validation.
BRANCH_PATTERN = r"^[A-Za-z0-9._/][A-Za-z0-9._/-]{0,254}$"


class RepositoryCreate(BaseModel):
    name: Text = Field(min_length=1, max_length=200)
    url: Text = Field(min_length=1, max_length=1000)
    stack: Literal["java"] = "java"
    build_tool: Literal["gradle", "maven"] | None = None
    autonomy_level: Literal["supervised", "standard", "autonomous"] = "supervised"
    config: dict[str, Any] = Field(default_factory=dict)


class RepositoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    url: str
    stack: str
    build_tool: str | None
    autonomy_level: str
    created_at: datetime


class RunCreate(BaseModel):
    repository_id: DbId
    base_branch: str = Field(default="main", pattern=BRANCH_PATTERN)
    request_text: Text = Field(min_length=1, max_length=20000)


class StageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: str
    attempt: int
    status: str
    summary: str | None
    checkpoint_sha: str | None
    started_at: datetime
    ended_at: datetime | None


class RunOut(BaseModel):
    id: int
    job_id: int
    work_item_id: int
    repository_id: int
    status: RunStatus
    current_stage: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    stages: list[StageOut]
