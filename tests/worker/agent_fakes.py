"""A scripted AgentRunner for stage-handler tests: no SDK, no LLM."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.agents.base import AgentEvent, AgentResult, AgentUsage
from app.agents.profiles import AgentProfile

Script = Callable[[Path], None]


@dataclass
class FakeRunner:
    """Runs `script(workdir)` (to change files like an agent would) and returns `result`."""

    script: Script | None = None
    result: AgentResult = field(default_factory=lambda: AgentResult("finished", "done", AgentUsage(100, 20, 0.5)))
    calls: list[tuple[AgentProfile, str]] = field(default_factory=list)

    def run(
        self,
        profile: AgentProfile,
        prompt: str,
        workdir: Path,
        on_event: Callable[[AgentEvent], None],
        session_id: str | None = None,
    ) -> AgentResult:
        self.calls.append((profile, prompt))
        on_event(AgentEvent("action", "file_editor create"))
        if self.script is not None:
            self.script(workdir)
        return self.result
