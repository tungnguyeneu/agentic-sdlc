"""Per-repository configuration (architecture §13), read from `repository.config`. Unknown keys are ignored."""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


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


class CoverageConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Literal["diff"] = "diff"
    threshold: float = Field(0.90, ge=0, le=1)
    branches: bool = False  # count branches (conditions) too, as Sonar does


class Budgets(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_tokens: int = Field(2_000_000, ge=1)


class RepoConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stack: Literal["java"] = "java"
    build_tool: Literal["gradle", "maven"] | None = None
    coverage: CoverageConfig = Field(default_factory=CoverageConfig)
    retry_caps: RetryCaps = Field(default_factory=RetryCaps)
    budgets: Budgets = Field(default_factory=Budgets)
    formatter: Literal["none", "spotless"] = "none"


def load_repo_config(raw: Mapping[str, Any]) -> RepoConfig:
    try:
        return RepoConfig.model_validate(dict(raw))
    except ValidationError as exc:
        raise InvalidRepoConfig(str(exc)) from exc
