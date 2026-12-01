"""The reviewer's verdict: `ReviewDoc` and the `submit_review` tool executor (M5 design decision 2)."""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from sdlc_worker.agents.openhands.tools import SubmitReviewAction, SubmitReviewExecutor
from sdlc_worker.agents.review import ReviewDoc

MET = {"id": "AC-1", "status": "met", "evidence": "GreetingTest.farewell"}
BLOCKING = {"severity": "blocking", "file": "src/main/A.java", "line": 3, "title": "NPE", "detail": "name may be null"}


def _action(**overrides: Any) -> SubmitReviewAction:
    fields: dict[str, Any] = {"summary": "looks fine", "criteria": [MET], "findings": [BLOCKING]}
    fields.update(overrides)
    return SubmitReviewAction.model_validate(fields)


def test_review_doc_rejects_extra_keys_and_duplicate_criteria() -> None:
    ReviewDoc.model_validate({"summary": "s", "criteria": [MET], "findings": []})
    with pytest.raises(ValidationError):
        ReviewDoc.model_validate({"summary": "s", "criteria": [], "findings": [], "verdict": "ok"})
    with pytest.raises(ValidationError):
        ReviewDoc.model_validate({"summary": "s", "criteria": [MET, MET], "findings": []})
    with pytest.raises(ValidationError):
        ReviewDoc.model_validate({"summary": "s", "criteria": [{**MET, "id": "X-1"}], "findings": []})
    with pytest.raises(ValidationError):
        ReviewDoc.model_validate({"summary": "s", "criteria": [], "findings": [{**BLOCKING, "severity": "major"}]})


def test_submit_review_writes_validated_json(tmp_path: Path) -> None:
    out = tmp_path / "state" / "review-1-1.json"
    observation = SubmitReviewExecutor(output_path=out, criteria_ids=("AC-1",))(_action())
    assert not observation.is_error
    assert "review recorded" in observation.text
    doc = ReviewDoc.model_validate_json(out.read_text())
    assert doc.findings[0].title == "NPE"
    assert json.loads(out.read_text())["criteria"][0]["id"] == "AC-1"


def test_submit_review_criteria_mismatch(tmp_path: Path) -> None:
    out = tmp_path / "review.json"
    action = _action(criteria=[MET, {**MET, "id": "AC-9"}])
    observation = SubmitReviewExecutor(output_path=out, criteria_ids=("AC-1", "AC-2"))(action)
    assert observation.is_error
    assert "missing: AC-2" in observation.text and "unknown: AC-9" in observation.text
    assert not out.exists()


def test_ask_human_executor_writes_json(tmp_path: Path) -> None:
    from sdlc_worker.agents.openhands.tools import AskHumanAction, AskHumanExecutor

    out = tmp_path / "state" / "question.json"
    executor = AskHumanExecutor(output_path=out)
    for bad in (
        AskHumanAction.model_construct(question="  ", options=[]),
        AskHumanAction.model_construct(question="which?", options=[f"o{i}" for i in range(11)]),
        AskHumanAction.model_construct(question="which?", options=["x" * 201]),
        AskHumanAction.model_construct(question="q" * 2001, options=[]),
    ):
        observation = executor(bad)
        assert observation.is_error
        assert not out.exists()
    observation = executor(AskHumanAction(question="Which port?", options=["8080", "9090"]))
    assert not observation.is_error
    assert observation.text == "question recorded; call finish"
    assert json.loads(out.read_text()) == {"question": "Which port?", "options": ["8080", "9090"]}
