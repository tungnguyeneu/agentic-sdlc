"""Public API schemas."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.states import RunStatus
from app.core.validation import validate_branch_name, validate_repo_url

MAX_ID = 2**31 - 1
DbId = Annotated[int, Field(ge=1, le=MAX_ID)]


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


# Postgres text columns reject NUL; refuse it at the edge instead of failing with a 500.
Text = Annotated[str, AfterValidator(_no_nul)]

# Values that reach git are validated here and again by the workspace.
RepoUrl = Annotated[str, AfterValidator(validate_repo_url)]
BranchName = Annotated[str, AfterValidator(validate_branch_name)]


class RepositoryCreate(BaseModel):
    name: Text = Field(min_length=1, max_length=200)
    url: RepoUrl = Field(min_length=1, max_length=1000)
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
    base_branch: BranchName = "main"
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
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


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
