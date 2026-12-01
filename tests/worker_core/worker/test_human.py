"""wait_for_human(): every human wait goes through it (CLAUDE.md rule 5)."""

import pytest

from sdlc_contract.errors import RunEnded
from sdlc_contract.human import (
    Decision,
    HumanDecision,
    HumanRequest,
    InlineComment,
    RequestKind,
    RequestStatus,
)
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import answer_section, render_human_feedback, wait_for_human
from tests.worker_core.worker.fakes import RecordingClient

REQUEST = HumanRequest(RequestKind.PLAN, Stage.PLAN, "plan", (Decision.APPROVE, Decision.REJECT))


def test_wait_for_human_returns_decision() -> None:
    approve = HumanDecision(Decision.APPROVE, comment="ok", actor="me")
    client = RecordingClient(decisions=[RequestStatus.PENDING, RequestStatus.PENDING, approve])
    assert wait_for_human(client, 1, REQUEST, poll_s=0.01) == approve
    calls = [name for name, _ in client.calls if name in ("request_human", "heartbeat", "human_reply")]
    assert calls == ["request_human"] + ["heartbeat", "human_reply"] * 3
    assert client.names("request_human") == [(1, REQUEST)]
    assert client.names("human_reply")[0] == (1, 1, 0.01)


def test_wait_for_human_expired_returns_parked() -> None:
    client = RecordingClient(decisions=[RequestStatus.EXPIRED])
    with pytest.raises(RunEnded) as ended:
        wait_for_human(client, 1, REQUEST, poll_s=0.01)
    assert ended.value.status is RunStatus.PARKED


def test_wait_for_human_abort_is_cancelled() -> None:
    for scripted in (HumanDecision(Decision.REJECT, actor="me"), RequestStatus.CANCELLED):
        client = RecordingClient(decisions=[scripted])
        with pytest.raises(RunEnded) as ended:
            wait_for_human(client, 1, REQUEST, poll_s=0.01)
        assert ended.value.status is RunStatus.CANCELLED


def test_wait_for_human_refuses_decision_not_offered() -> None:
    client = RecordingClient(decisions=[HumanDecision(Decision.EDIT, actor="me")])
    with pytest.raises(ValueError, match="edit was not offered"):
        wait_for_human(client, 1, REQUEST, poll_s=0.01)


def test_render_human_feedback() -> None:
    decision = HumanDecision(
        Decision.REQUEST_CHANGES,
        comment="Use a record.\n",
        inline_comments=(
            InlineComment("rename this", file="src/main/java/A.java", line=12),
            InlineComment("whole file", file="README.md"),
            InlineComment("too vague", criterion="AC-2"),
        ),
    )
    assert render_human_feedback("Change request (round 1)", decision) == (
        "## Change request (round 1)\n"
        "\n"
        "Use a record.\n"
        "\n"
        "### Inline comments\n"
        "\n"
        "- src/main/java/A.java:12: rename this\n"
        "- README.md: whole file\n"
        "- AC-2: too vague\n"
    )
    assert render_human_feedback("Hint from a human", HumanDecision(Decision.RETRY)) == "## Hint from a human\n"


def test_answer_section() -> None:
    assert answer_section("Which port?", "8080") == (
        "## Answer from a human\n\n**Question:** Which port?\n\n**Answer:** 8080\n"
    )
