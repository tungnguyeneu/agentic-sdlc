"""Public API schemas."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from sdlc_contract.human import Decision, RequestKind, RequestStatus
from sdlc_contract.mailbox import BODY_REQUIRED, MAX_BODY_CHARS, MessageStatus, MessageType
from sdlc_contract.states import RunStatus, Stage
from sdlc_contract.validation import validate_branch_name, validate_repo_url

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
    config: dict[str, Any]
    created_at: datetime


class RepositoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    autonomy_level: Literal["supervised", "standard", "autonomous"] | None = None
    build_tool: Literal["gradle", "maven"] | None = None
    config: dict[str, Any] | None = None


class RunCreate(BaseModel):
    repository_id: DbId
    base_branch: BranchName = "main"
    request_text: Text = Field(min_length=1, max_length=20000)
    launcher: Literal["local", "docker"] | None = None  # None: the server default (SDLC_LAUNCHER)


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
    pr_url: str | None = None
    pending_approval_id: int | None = None
    request_text: str = ""
    run_branch: str | None = None
    repository_name: str = ""
    job_kind: str = "initial"
    launcher: str = "docker"


class FollowUpIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_text: Text = Field(min_length=1, max_length=20000)
    entry_stage: Literal[Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT] = Stage.PLAN
    launcher: Literal["local", "docker"] | None = None  # None: the server default (SDLC_LAUNCHER)


class JobOut(BaseModel):
    id: int
    kind: str
    request_text: str
    entry_stage: str
    status: str
    created_at: datetime
    run_ids: list[int]


class WorkItemOut(BaseModel):
    id: int
    repository_id: int
    base_branch: str
    branch: str | None
    pr_url: str | None
    jobs: list[JobOut]


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: MessageType
    body: Text = Field("", max_length=MAX_BODY_CHARS)

    @model_validator(mode="after")
    def _body_when_required(self) -> "MessageIn":
        if self.type in BODY_REQUIRED and not self.body.strip():
            raise ValueError(f"a {self.type} message needs a body")
        return self


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    work_item_id: int
    run_id: int | None
    type: MessageType
    body: str
    sender: str
    status: MessageStatus
    note: str | None
    created_at: datetime
    delivered_at: datetime | None
    settled_at: datetime | None


class InlineCommentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Text = Field(min_length=1, max_length=4000)
    file: Text | None = Field(None, max_length=1000)
    line: int | None = Field(None, ge=1, le=MAX_ID)
    criterion: str | None = Field(None, pattern=r"^AC-[1-9][0-9]{0,2}$")


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Decision
    comment: Text = Field("", max_length=20000)
    reentry_stage: Stage | None = None
    inline_comments: list[InlineCommentIn] = Field(default_factory=list, max_length=200)
    plan: dict[str, Any] | None = None  # `edit` only: the full edited plan
    answer: Text | None = Field(None, max_length=20000)  # `answer` only


class ArtifactRef(BaseModel):
    name: str
    version: int


class ApprovalOut(BaseModel):
    id: int
    run_id: int
    stage: Stage
    kind: RequestKind
    status: RequestStatus
    summary: str
    options: list[Decision]
    allowed_reentry: dict[str, list[Stage]]  # per offered decision that takes a re-entry stage
    artifacts: list[ArtifactRef]
    checkpoint_sha: str | None
    suggested_reentry: Stage | None
    question: str | None
    choices: list[str]
    requested_at: datetime
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision: Decision | None
    comment: str | None
    reentry_stage: Stage | None
    inline_comments: list[dict[str, Any]]
    plan: dict[str, Any] | None
    answer: str | None


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    version: int
    sha256: str
    created_at: datetime


class LogLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ts: datetime
    stage: str | None
    level: str
    text: str
