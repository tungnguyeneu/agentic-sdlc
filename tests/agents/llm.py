"""Scripted LLM helpers: the SDK's TestLLM, plus a subclass that records what the agent sent."""

import json
from typing import Any

from openhands.sdk.llm import LLMResponse, Message, MessageToolCall, TextContent
from openhands.sdk.testing import TestLLM


def tool_call(name: str, n: int = 1, **arguments: Any) -> Message:
    call = MessageToolCall(id=f"call-{n}", name=name, arguments=json.dumps(arguments), origin="completion")
    return Message(role="assistant", content=[TextContent(text="")], tool_calls=[call])


def finish(message: str = "done", n: int = 99) -> Message:
    return tool_call("finish", n, message=message)


class RecordingLLM(TestLLM):
    """Keeps the text of every message the agent sent, to assert what reached the model."""

    __test__ = False

    def model_post_init(self, context: Any) -> None:
        super().model_post_init(context)
        self._sent: list[str] = []
        self._requests: list[str] = []  # the whole text of each request, in order

    @property
    def requests(self) -> list[str]:
        return list(self._requests)

    @property
    def sent_text(self) -> str:
        return "\n".join(self._sent)

    def completion(self, messages: list[Message], *args: Any, **kwargs: Any) -> LLMResponse:
        texts = [c.text for message in messages for c in message.content if isinstance(c, TextContent)]
        self._sent.extend(texts)
        self._requests.append("\n".join(texts))
        return super().completion(messages, *args, **kwargs)
