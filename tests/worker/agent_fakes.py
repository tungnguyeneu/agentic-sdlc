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
    inboxes: list[Callable[[], list[str]] | None] = field(default_factory=list)
    on_run: Callable[[Callable[[], list[str]] | None], None] | None = None  # e.g. read the inbox mid-run

    def run(
        self,
        profile: AgentProfile,
        prompt: str,
        workdir: Path,
        on_event: Callable[[AgentEvent], None],
        session_id: str | None = None,
        inbox: Callable[[], list[str]] | None = None,
    ) -> AgentResult:
        self.calls.append((profile, prompt))
        self.inboxes.append(inbox)
        if self.on_run is not None:
            self.on_run(inbox)
        on_event(AgentEvent("action", "file_editor create"))
        if self.script is not None:
            self.script(workdir)
        return self.result
