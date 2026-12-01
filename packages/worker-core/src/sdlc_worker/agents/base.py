"""The agent engine interface (architecture §4). Stage handlers depend on this, never on the SDK."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from sdlc_worker.agents.profiles import AgentProfile

MAX_EVENT_CHARS = 2000

EventKind = Literal["action", "observation", "message", "error"]
AgentStatus = Literal["finished", "max_iterations", "stuck", "error"]


@dataclass(frozen=True)
class AgentEvent:
    kind: EventKind
    text: str


@dataclass(frozen=True)
class AgentUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class AgentResult:
    status: AgentStatus
    final_message: str
    usage: AgentUsage
    error: str | None = None


@dataclass(frozen=True)
class InboxNote:
    """A human note for a running agent. The runner calls `sent()` once the note is in the conversation; a note
    it never sends stays the worker's to show later (architecture §7)."""

    text: str
    sent: Callable[[], None]


Inbox = Callable[[], list[InboxNote]]


class AgentRunner(Protocol):
    def run(
        self,
        profile: AgentProfile,
        prompt: str,
        workdir: Path,
        on_event: Callable[[AgentEvent], None],
        session_id: str | None = None,
        inbox: Inbox | None = None,
    ) -> AgentResult:
        """`inbox`, polled between agent turns (never mid tool call), returns human notes to send to the agent as
        user messages (architecture §7); the runner calls each note's `sent()` after sending it."""
        ...
