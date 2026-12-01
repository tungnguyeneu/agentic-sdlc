"""The worker <-> control plane wire format (M8 design decision 2): exact round trips."""

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.human import (
    Decision,
    HumanDecision,
    HumanReply,
    HumanRequest,
    InlineComment,
    RequestKind,
    RequestStatus,
)
from sdlc_contract.states import Stage
from sdlc_contract.wire import (
    job_from_json,
    job_to_json,
    reply_from_json,
    reply_to_json,
    report_from_json,
    report_to_json,
    request_from_json,
    request_to_json,
)


def test_wire_round_trips() -> None:
    job = JobSpec(
        1,
        2,
        3,
        "file:///r.git",
        "main",
        "agent/wi-3",
        "add x",
        Stage.TESTS,
        {"a": {"b": 1}},
        "java",
        "gradle",
        "standard",
    )
    assert job_from_json(job_to_json(job)) == job
    report = StageReport(Stage.BUILD, False, "build: 1 failure", "a" * 40, 10, 2, 0.25)
    assert report_from_json(report_to_json(report)) == report
    request = HumanRequest(
        RequestKind.PRE_PR,
        Stage.PR,
        "ready",
        (Decision.APPROVE, Decision.REQUEST_CHANGES),
        artifacts=(("diff.patch", 2), ("pr.md", 1)),
        checkpoint_sha="b" * 40,
        suggested_reentry=Stage.IMPLEMENT,
        question="q?",
        choices=("x", "y"),
    )
    assert request_from_json(request_to_json(request)) == request
    decision = HumanDecision(
        Decision.REQUEST_CHANGES,
        comment="c",
        reentry_stage=Stage.PLAN,
        inline_comments=(InlineComment("t", file="A.java", line=3), InlineComment("u", criterion="AC-1")),
        plan={"title": "p"},
        answer=None,
        actor="me",
    )
    for reply in (HumanReply(RequestStatus.DECIDED, decision), HumanReply(RequestStatus.PENDING)):
        assert reply_from_json(reply_to_json(reply)) == reply
