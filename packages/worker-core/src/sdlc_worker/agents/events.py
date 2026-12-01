"""SDK events to `AgentEvent`s for live logs, with secrets redacted and text truncated (architecture §4, §12.2)."""

from collections.abc import Sequence

from openhands.sdk.event import ActionEvent, AgentErrorEvent, Event, MessageEvent, ObservationEvent
from openhands.sdk.event.conversation_error import ConversationErrorEvent
from openhands.sdk.llm import TextContent

from sdlc_worker.agents.base import MAX_EVENT_CHARS, AgentEvent, EventKind


class Redactor:
    def __init__(self, secrets: Sequence[str]) -> None:
        self._secrets = sorted({s for s in secrets if s}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text


def _truncate(text: str) -> str:
    return text if len(text) <= MAX_EVENT_CHARS else text[: MAX_EVENT_CHARS - 1] + "…"


def _describe(event: Event) -> tuple[EventKind, str] | None:
    if isinstance(event, ActionEvent):
        action = event.action.model_dump_json(exclude={"kind"}) if event.action is not None else ""
        return "action", f"{event.tool_name} {action}"
    if isinstance(event, ObservationEvent):
        return "observation", event.observation.text
    if isinstance(event, AgentErrorEvent):
        return "error", event.error
    if isinstance(event, ConversationErrorEvent):
        return "error", f"{event.code}: {event.detail}"
    if isinstance(event, MessageEvent) and event.source == "agent":
        return "message", "".join(c.text for c in event.llm_message.content if isinstance(c, TextContent))
    return None


def to_agent_event(event: Event, redact: Redactor) -> AgentEvent | None:
    """Redaction runs before truncation, so a secret cut in half by the limit is never shown."""
    described = _describe(event)
    if described is None:
        return None
    kind, text = described
    return AgentEvent(kind=kind, text=_truncate(redact(text)))
