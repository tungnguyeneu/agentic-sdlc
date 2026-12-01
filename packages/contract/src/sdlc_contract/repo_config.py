"""Per-repository configuration (architecture §13), read from `repository.config`. Unknown keys are ignored."""

import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class InvalidRepoConfig(ValueError):
    pass


class RetryCaps(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    plan: int = Field(3, ge=0)
    tests: int = Field(3, ge=0)
    build: int = Field(3, ge=0)
    style: int = Field(3, ge=0)
    coverage: int = Field(3, ge=0)
    review: int = Field(3, ge=0)
    sonar: int = Field(3, ge=0)
    global_: int = Field(6, ge=0, alias="global")
    change_rounds: int = Field(3, ge=0)  # human change requests per approval kind (architecture §6)


class CoverageConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Literal["diff"] = "diff"
    threshold: float = Field(0.90, ge=0, le=1)
    branches: bool = False  # count branches (conditions) too, as Sonar does


class Budgets(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_tokens: int = Field(2_000_000, ge=1)


class SonarConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_key: str | None = Field(None, pattern=r"^[A-Za-z0-9_.:-]{1,400}$")

    @field_validator("project_key")
    @classmethod
    def _not_numeric(cls, value: str | None) -> str | None:
        if value is not None and value.isdigit():
            raise ValueError("a Sonar project key needs at least one non-digit")
        return value


class OptionalGates(BaseModel):
    model_config = ConfigDict(extra="ignore")

    triage: bool = False  # classify failed build gates with an LLM call (architecture §3)
    approve_tests: bool = False  # ask a human to approve the tests whatever the autonomy level
    approve_plan: bool = True  # false: no plan approval at any autonomy level (tests and pre-PR are unchanged)


def default_project_key(repository_url: str) -> str:
    """The Sonar project key when the repo config has none: the URL's last path segment, without `.git`."""
    name = repository_url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    key = re.sub(r"[^A-Za-z0-9_.:-]", "-", name)[:400] or "repo"
    return f"sdlc-{key}" if key.isdigit() else key


class RepoConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stack: Literal["java"] = "java"
    build_tool: Literal["gradle", "maven"] | None = None
    coverage: CoverageConfig = Field(default_factory=CoverageConfig)
    retry_caps: RetryCaps = Field(default_factory=RetryCaps)
    budgets: Budgets = Field(default_factory=Budgets)
    formatter: Literal["none", "spotless"] = "none"
    sonar: SonarConfig = Field(default_factory=SonarConfig)
    optional_gates: OptionalGates = Field(default_factory=OptionalGates)


def load_repo_config(raw: Mapping[str, Any]) -> RepoConfig:
    try:
        return RepoConfig.model_validate(dict(raw))
    except ValidationError as exc:
        raise InvalidRepoConfig(str(exc)) from exc
