"""Agent profiles: versioned YAML per role plus a Markdown prompt (architecture §4, M4 design decision 5).

Write paths, protected paths and commands are not in the YAML: the worker binds them from the stack pack at run time.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

PROFILES_DIR = Path(__file__).parent / "profiles"
PROMPTS_DIR = Path(__file__).parent / "prompts"

ToolName = Literal["file_editor", "glob", "grep", "run_command"]


class AgentProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    version: int = Field(ge=1)
    prompt: str
    tools: tuple[ToolName, ...]
    max_iterations: int = Field(100, ge=1)
    model: str | None = None  # None: the SDLC_LLM_MODEL setting
    writable: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    commands: tuple[tuple[str, ...], ...] = ()

    def bind(
        self, *, writable: tuple[str, ...], protected: tuple[str, ...], commands: tuple[tuple[str, ...], ...]
    ) -> "AgentProfile":
        return self.model_copy(update={"writable": writable, "protected": protected, "commands": commands})

    def system_text(self) -> str:
        return (PROMPTS_DIR / self.prompt).read_text()


def load_profile(role: str) -> AgentProfile:
    raw = yaml.safe_load((PROFILES_DIR / f"{role}.yaml").read_text())
    return AgentProfile.model_validate(raw)
