"""The reviewer's verdict (architecture §3 stage 7, M5 design decisions 2–4): structured JSON, judged by code."""

from collections import Counter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["blocking", "suggestion"]
    file: str = Field("", max_length=500)  # repo-relative path; "" for a general finding
    line: int | None = Field(None, ge=1)
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field("", max_length=2000)


class CriterionVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^AC-[1-9][0-9]{0,2}$")
    status: Literal["met", "not_met"]
    evidence: str = Field("", max_length=1000)  # e.g. a test name or file:line


class ReviewDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=2000)
    criteria: list[CriterionVerdict] = Field(default_factory=list, max_length=30)
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _unique_criteria(self) -> "ReviewDoc":
        duplicates = sorted(i for i, n in Counter(c.id for c in self.criteria).items() if n > 1)
        if duplicates:
            raise ValueError(f"duplicate criteria: {', '.join(duplicates)}")
        return self
