"""Failure triage (architecture §3, M5 design decision 17): one LLM call classifies a failed build gate.

The model only returns JSON, validated here; code decides what happens next: `impl_bug` goes back to Implement,
anything else escalates. Invalid output means no triage (the usual routing).
"""

import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sdlc_worker.agents.base import AgentUsage

if TYPE_CHECKING:
    from openhands.sdk.llm import LLM

MAX_TRIAGE_DIFF_CHARS = 30_000
MAX_TRIAGE_FEEDBACK_CHARS = 30_000

TRIAGE_PROMPT = """You classify why a build failed after an agent changed a repository. Answer with JSON only:
{"category": "<impl_bug | test_bug | spec_ambiguity | env_issue>", "reason": "<one or two sentences>"}

- impl_bug: the implementation is wrong or incomplete; the tests are right.
- test_bug: a test is wrong (it contradicts the request or tests something the request does not ask for).
- spec_ambiguity: the request is unclear or contradictory, so neither side can be called wrong.
- env_issue: the failure comes from the environment (network, dependency download, JDK, timeouts), not the code."""


class Triage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal["impl_bug", "test_bug", "spec_ambiguity", "env_issue"]
    reason: str = Field(min_length=1, max_length=1000)


def _json_text(text: str) -> str:
    match = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    return (match[1] if match else text).strip()


def classify_failure(llm: "LLM", *, request: str, feedback_md: str, diff: str) -> tuple[Triage | None, AgentUsage]:
    from openhands.sdk.llm import Message, TextContent

    user = (
        f"# Request\n\n{request}\n\n# Build failure\n\n{feedback_md[:MAX_TRIAGE_FEEDBACK_CHARS]}\n\n"
        f"# Diff against the run base\n\n{diff[:MAX_TRIAGE_DIFF_CHARS]}\n"
    )
    response = llm.completion(
        [
            Message(role="system", content=[TextContent(text=TRIAGE_PROMPT)]),
            Message(role="user", content=[TextContent(text=user)]),
        ]
    )
    tokens = response.metrics.accumulated_token_usage
    usage = AgentUsage(
        input_tokens=tokens.prompt_tokens if tokens else 0,
        output_tokens=tokens.completion_tokens if tokens else 0,
        cost_usd=response.metrics.accumulated_cost,
    )
    text = "".join(c.text for c in response.message.content if isinstance(c, TextContent))
    try:
        return Triage.model_validate_json(_json_text(text)), usage
    except ValidationError:
        return None, usage
