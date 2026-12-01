"""The plan an agent writes in the Plan stage (`.sdlc/plan.json`, M4 design decision 7)."""

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PlanTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^T-[1-9][0-9]{0,2}$")
    title: str = Field(min_length=1, max_length=200)
    details: str = Field("", max_length=4000)


class AcceptanceCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^AC-[1-9][0-9]{0,2}$")
    text: str = Field(min_length=1, max_length=2000)


class PlanDoc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    summary: str = Field("", max_length=4000)
    tasks: list[PlanTask] = Field(min_length=1, max_length=30)
    acceptance_criteria: list[AcceptanceCriterion] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def _unique_ids(self) -> "PlanDoc":
        ids = Counter([t.id for t in self.tasks] + [c.id for c in self.acceptance_criteria])
        duplicates = sorted(i for i, n in ids.items() if n > 1)
        if duplicates:
            raise ValueError(f"duplicate ids: {', '.join(duplicates)}")
        return self
