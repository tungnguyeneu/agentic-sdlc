"""Agent profiles: a versioned `profile.yaml` per step plus its system prompt (architecture §4); both are loaded by
`sdlc_worker.prompts` from the prompt files.

Write paths, protected paths and commands are not in the YAML: the worker binds them from the stack pack at run time.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ToolName = Literal["file_editor", "glob", "grep", "run_command", "submit_review", "ask_human"]


class AgentProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    version: int = Field(ge=1)
    system: str = ""  # system.md plus the rules, set by the prompt loader
    tools: tuple[ToolName, ...]
    max_iterations: int = Field(100, ge=1)
    model: str | None = None  # None: the SDLC_LLM_MODEL setting
    read_only: bool = False  # bind() ignores the stage allowlist: no write is ever allowed (the reviewer)
    # Bound at run time from the stack pack and the stage:
    writable: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    commands: tuple[tuple[str, ...], ...] = ()
    review_output: str | None = None  # submit_review writes here (state directory, outside the repository)
    criteria_ids: tuple[str, ...] = ()  # submit_review requires exactly these acceptance criteria ids
    question_output: str | None = None  # ask_human writes here (state directory, outside the repository)

    @model_validator(mode="after")
    def _read_only_has_no_shell(self) -> "AgentProfile":
        if self.read_only and "run_command" in self.tools:
            raise ValueError("a read-only profile cannot have run_command")
        return self

    def bind(
        self,
        *,
        writable: tuple[str, ...],
        protected: tuple[str, ...],
        commands: tuple[tuple[str, ...], ...],
        review_output: str | None = None,
        criteria_ids: tuple[str, ...] = (),
        question_output: str | None = None,
    ) -> "AgentProfile":
        return self.model_copy(
            update={
                "writable": () if self.read_only else writable,
                "protected": protected,
                "commands": commands,
                "review_output": review_output,
                "criteria_ids": criteria_ids,
                "question_output": question_output,
            }
        )

    def system_text(self) -> str:
        return self.system
