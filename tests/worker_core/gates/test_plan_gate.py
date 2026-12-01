import json
from pathlib import Path

from sdlc_contract.plan import PlanDoc
from sdlc_worker.gates.plan import MAX_PLAN_BYTES, PLAN_PATH, check_plan

VALID = {
    "title": "Farewell",
    "summary": "Add a farewell greeting.",
    "tasks": [
        {"id": "T-1", "title": "Service method", "details": "GreetingService.farewell"},
        {"id": "T-2", "title": "Endpoint", "details": "GET /farewell"},
    ],
    "acceptance_criteria": [
        {"id": "AC-1", "text": "farewell('Bob') returns 'Goodbye, Bob!'"},
        {"id": "AC-2", "text": "GET /farewell?name= returns 400"},
    ],
}


def _write(root: Path, content: str | bytes) -> Path:
    path = root / PLAN_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    return path


def test_plan_gate_passes_valid_plan(tmp_path: Path) -> None:
    _write(tmp_path, json.dumps(VALID))
    result, doc = check_plan(tmp_path)
    assert result.passed, result
    assert result.summary == "plan: 2 task(s), 2 acceptance criteria"
    assert isinstance(doc, PlanDoc) and doc.acceptance_criteria[1].id == "AC-2"


def test_plan_gate_reports_validation_errors(tmp_path: Path) -> None:
    bad = dict(VALID, acceptance_criteria=[])
    _write(tmp_path, json.dumps(bad))
    result, doc = check_plan(tmp_path)
    assert not result.passed and doc is None
    assert result.summary.startswith("plan: ") and "validation error" in result.summary
    assert "acceptance_criteria" in result.feedback_md
    duplicated = dict(VALID, tasks=[VALID["tasks"][0], VALID["tasks"][0]])  # type: ignore[index]
    _write(tmp_path, json.dumps(duplicated))
    result, _ = check_plan(tmp_path)
    assert not result.passed and "duplicate ids: T-1" in result.feedback_md
    wrong_id = dict(VALID, acceptance_criteria=[{"id": "X", "text": "t"}])
    _write(tmp_path, json.dumps(wrong_id))
    result, _ = check_plan(tmp_path)
    assert not result.passed and "acceptance_criteria.0.id" in result.feedback_md


def test_plan_gate_rejects_hostile_files(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    result, _ = check_plan(root)
    assert (result.passed, result.summary) == (False, f"plan: {PLAN_PATH} missing")

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(VALID))
    (root / ".sdlc").mkdir()
    (root / PLAN_PATH).symlink_to(outside)
    result, doc = check_plan(root)
    assert (result.passed, result.summary, doc) == (False, f"plan: {PLAN_PATH} is a symlink", None)
    (root / PLAN_PATH).unlink()

    _write(root, b"x" * (MAX_PLAN_BYTES + 1))
    result, _ = check_plan(root)
    assert not result.passed and result.summary.startswith("plan: too large")

    _write(root, "[" * 100000)
    result, _ = check_plan(root)
    assert not result.passed and result.summary.startswith("plan: ")

    _write(root, b"\xff\xfe")
    result, _ = check_plan(root)
    assert not result.passed and result.summary.startswith("plan: ")

    (root / PLAN_PATH).unlink()
    (root / ".sdlc").rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "plan.json").write_text(json.dumps(VALID))
    (root / ".sdlc").symlink_to(elsewhere)
    result, _ = check_plan(root)
    assert not result.passed and "outside" in result.summary
