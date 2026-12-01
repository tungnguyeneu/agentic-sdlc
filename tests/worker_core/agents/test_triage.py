"""Failure triage: one LLM call classifies a failed build gate as validated JSON (M5 design decision 17)."""

from openhands.sdk.llm import Message, TextContent
from openhands.sdk.testing import TestLLM

from sdlc_worker.agents.triage import MAX_TRIAGE_DIFF_CHARS, classify_failure
from tests.worker_core.agents.llm import RecordingLLM


def _llm(text: str) -> TestLLM:
    return TestLLM.from_messages([Message(role="assistant", content=[TextContent(text=text)])])


def test_classify_failure_parses_fenced_json() -> None:
    reply = '```json\n{"category": "test_bug", "reason": "the test expects Hi, the spec says Hello"}\n```'
    triage, usage = classify_failure(_llm(reply), request="r", feedback_md="## Build\n- x", diff="+a")
    assert triage is not None and triage.category == "test_bug" and "spec says" in triage.reason
    assert (usage.input_tokens, usage.output_tokens) == (0, 0)


def test_classify_failure_invalid_is_none() -> None:
    assert classify_failure(_llm("maybe a bug"), request="r", feedback_md="f", diff="d")[0] is None
    assert (
        classify_failure(_llm('{"category": "flaky", "reason": "x"}'), request="r", feedback_md="f", diff="d")[0]
        is None
    )


def test_classify_failure_prompt_caps_diff() -> None:
    llm = RecordingLLM.from_messages([Message(role="assistant", content=[TextContent(text="{}")])])
    classify_failure(llm, request="the request", feedback_md="## Build failed", diff="+" + "x" * 100_000)
    sent = llm.sent_text
    assert "the request" in sent and "## Build failed" in sent and "impl_bug" in sent
    assert "x" * MAX_TRIAGE_DIFF_CHARS not in sent
