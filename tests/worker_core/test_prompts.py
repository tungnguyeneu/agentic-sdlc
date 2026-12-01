"""Prompts as files: `prompts/common/<step>/` then the stack's `prompts/<step>/` (architecture §4)."""

from pathlib import Path

import pytest

from sdlc_worker.prompts import STEPS, PromptError, check_all, load_step

REPO = Path(__file__).resolve().parents[2]
PROFILE = "role: planner\nversion: 1\ntools: [file_editor]\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _common(tmp: Path, **extra: str) -> Path:
    files = {"plan/profile.yaml": PROFILE, "plan/system.md": "common system\n", "plan/task.md": "Do ${request}.\n"}
    return _write(tmp / "common", {**files, **extra})


def test_stack_file_replaces_common(tmp_path: Path) -> None:
    common = _common(tmp_path)
    stack = _write(tmp_path / "java", {"plan/system.md": "java system\n"})
    step = load_step("plan", common, stack)
    assert step.system.startswith("java system")
    assert step.render(request="x") == "Do x."  # one trailing newline of task.md is dropped
    assert step.profile.role == "planner"


def test_rules_append_common_first_in_name_order(tmp_path: Path) -> None:
    common = _common(tmp_path, **{"plan/rules/20-b.md": "common B\n", "plan/rules/10-a.md": "common A\n"})
    stack = _write(tmp_path / "java", {"plan/rules/05-j.md": "java J\n"})
    system = load_step("plan", common, stack).system
    assert system.index("common system") < system.index("common A") < system.index("common B") < system.index("java J")


def test_rules_are_not_templates(tmp_path: Path) -> None:
    common = _common(tmp_path, **{"plan/rules/10-gradle.md": "Use ${project.version} and $HOME.\n"})
    step = load_step("plan", common, None)
    assert "Use ${project.version} and $HOME." in step.system


def test_unknown_placeholder_is_refused(tmp_path: Path) -> None:
    common = _common(tmp_path, **{"plan/task.md": "Do ${request} ${nope}\n"})
    with pytest.raises(PromptError, match=r"task\.md.*nope"):
        load_step("plan", common, None)


def test_missing_task_file_is_refused(tmp_path: Path) -> None:
    common = _write(tmp_path / "common", {"plan/profile.yaml": PROFILE, "plan/system.md": "s\n"})
    with pytest.raises(PromptError, match="task.md"):
        load_step("plan", common, None)


def test_files_and_hashes_are_listed(tmp_path: Path) -> None:
    common = _common(tmp_path, **{"plan/rules/10-a.md": "A\n"})
    stack = _write(tmp_path / "java", {"plan/task.md": "Java ${request}\n"})
    files = dict(load_step("plan", common, stack).files)
    assert set(files) == {
        "common/plan/profile.yaml",
        "common/plan/system.md",
        "java/plan/task.md",
        "common/plan/rules/10-a.md",
    }
    assert all(len(h) == 64 for h in files.values())


def test_shipped_prompts_are_complete() -> None:
    from sdlc_worker_java import JavaPack

    stack = JavaPack().prompts_dir()
    assert stack is not None and stack.is_dir()
    check_all(REPO / "prompts" / "common", stack)
    assert set(STEPS) == {"plan", "tests", "implement", "review", "triage"}
