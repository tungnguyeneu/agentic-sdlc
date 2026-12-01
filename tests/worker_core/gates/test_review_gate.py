"""The review verdict is plain code over the reviewer's JSON (M5 design decision 4)."""

from typing import Any

from sdlc_worker.agents.review import ReviewDoc
from sdlc_worker.gates.review import review_verdict


def _doc(criteria: list[dict[str, Any]], findings: list[dict[str, Any]]) -> ReviewDoc:
    return ReviewDoc.model_validate({"summary": "s", "criteria": criteria, "findings": findings})


MET = [{"id": "AC-1", "status": "met"}, {"id": "AC-2", "status": "met"}]
SUGGESTION = {"severity": "suggestion", "file": "src/main/A.java", "line": 4, "title": "rename x", "detail": "clearer"}
BLOCKING = {"severity": "blocking", "file": "src/main/A.java", "line": 9, "title": "NPE", "detail": "name may be null"}


def test_review_verdict_passes_with_suggestions_only() -> None:
    result = review_verdict(_doc(MET, [SUGGESTION]))
    assert (result.gate, result.passed) == ("review", True)
    assert result.summary == "review: 0 blocking, 1 suggestion(s); 2/2 criteria met"
    assert result.feedback_md == ""


def test_review_verdict_fails_on_blocking_finding() -> None:
    general = {"severity": "blocking", "title": "no error handling", "detail": "blank names accepted"}
    file_only = {"severity": "blocking", "file": "src/main/B.java", "title": "dead code"}
    result = review_verdict(_doc(MET, [BLOCKING, general, file_only]))
    assert (result.passed, result.summary) == (False, "review: 3 blocking finding(s), 0 criteria not met")
    assert result.feedback_md.startswith("## Review\n")
    assert "- src/main/A.java:9: NPE — name may be null" in result.feedback_md
    assert "- (general): no error handling — blank names accepted" in result.feedback_md
    assert "- src/main/B.java: dead code" in result.feedback_md


def test_review_verdict_fails_on_not_met_criterion() -> None:
    criteria = [MET[0], {"id": "AC-2", "status": "not_met", "evidence": "no test for blank name"}]
    result = review_verdict(_doc(criteria, []))
    assert (result.passed, result.summary) == (False, "review: 0 blocking finding(s), 1 criteria not met")
    assert "- AC-2 not met: no test for blank name" in result.feedback_md


def test_review_verdict_feedback_excludes_suggestions() -> None:
    result = review_verdict(_doc(MET, [BLOCKING, SUGGESTION]))
    assert "rename x" not in result.feedback_md
