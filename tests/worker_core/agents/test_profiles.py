from pathlib import Path

import pytest
from pydantic import ValidationError

from sdlc_worker.agents.profiles import AgentProfile
from sdlc_worker.prompts import PromptError, default_common_dir, load_step
from sdlc_worker_java import JavaPack

ROLES = {"plan": "planner", "tests": "test_writer", "implement": "implementer", "review": "reviewer"}


def load_profile(step: str) -> AgentProfile:
    """The shipped profile of a step, with its system prompt (common files plus the Java pack's)."""
    return load_step(step, default_common_dir(), JavaPack().prompts_dir(), stack_name="java").profile


def test_load_shipped_profiles() -> None:
    planner = load_profile("plan")
    assert planner.role == "planner"
    assert planner.tools == ("file_editor", "glob", "grep", "ask_human")
    assert "run_command" in load_profile("tests").tools
    assert "run_command" in load_profile("implement").tools
    for step, role in ROLES.items():
        profile = load_profile(step)
        assert profile.role == role and profile.version >= 1
        assert profile.system_text().strip()


def test_profile_rejects_unknown_keys_and_tools(tmp_path: Path) -> None:
    for name, text in (("x", "shell: true\ntools: [file_editor]\n"), ("y", "tools: [terminal]\n")):
        root = tmp_path / name / "plan"
        root.mkdir(parents=True)
        (root / "profile.yaml").write_text(f"role: {name}\nversion: 1\n{text}")
        (root / "system.md").write_text("s\n")
        (root / "task.md").write_text("t\n")
        with pytest.raises(PromptError, match="profile.yaml is invalid"):
            load_step("plan", tmp_path / name, None)


def test_bind_sets_runtime_policy() -> None:
    original = load_profile("implement")
    bound = original.bind(writable=("src/**",), protected=("gradlew*",), commands=(("./gradlew",),))
    assert (bound.writable, bound.protected, bound.commands) == (("src/**",), ("gradlew*",), (("./gradlew",),))
    assert (original.writable, original.protected, original.commands) == ((), (), ())
    assert isinstance(bound, AgentProfile)


def _reviewer(**extra: object) -> AgentProfile:
    tools = ("file_editor", "glob", "grep", "submit_review")
    return AgentProfile.model_validate({"role": "r", "version": 1, "tools": tools, "read_only": True, **extra})


def test_read_only_profile_binds_no_writes() -> None:
    bound = _reviewer().bind(
        writable=("src/main/**",), protected=(), commands=(), review_output="/s/review.json", criteria_ids=("AC-1",)
    )
    assert bound.writable == ()
    assert (bound.review_output, bound.criteria_ids) == ("/s/review.json", ("AC-1",))


def test_read_only_profile_rejects_run_command() -> None:
    with pytest.raises(ValidationError):
        _reviewer(tools=("file_editor", "run_command"))


def test_profiles_have_ask_human() -> None:
    for step in ("plan", "tests", "implement"):
        assert "ask_human" in load_profile(step).tools, step
        assert "If the request is ambiguous" in load_profile(step).system_text(), step
    assert "ask_human" not in load_profile("review").tools
    bound = load_profile("plan").bind(writable=(), protected=(), commands=(), question_output="/s/q.json")
    assert bound.question_output == "/s/q.json"


def test_java_rules_reach_the_java_system_prompts() -> None:
    assert "Checkstyle" in load_profile("implement").system_text()
    assert "@SuppressWarnings" in load_profile("review").system_text()
    assert "Checkstyle" not in load_step("implement", default_common_dir(), None).system
