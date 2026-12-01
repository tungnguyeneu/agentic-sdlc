from pathlib import Path

import pytest
from pydantic import ValidationError

from sdlc_worker.agents import profiles
from sdlc_worker.agents.profiles import AgentProfile, load_profile


def test_load_shipped_profiles() -> None:
    planner = load_profile("planner")
    assert planner.role == "planner"
    assert planner.tools == ("file_editor", "glob", "grep", "ask_human")
    assert "run_command" in load_profile("test_writer").tools
    assert "run_command" in load_profile("implementer").tools
    for role in ("planner", "test_writer", "implementer"):
        profile = load_profile(role)
        assert profile.version >= 1
        assert profile.system_text().strip()


def test_profile_rejects_unknown_keys_and_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiles, "PROFILES_DIR", tmp_path)
    (tmp_path / "x.yaml").write_text("role: x\nversion: 1\nprompt: planner.md\ntools: [file_editor]\nshell: true\n")
    with pytest.raises(ValidationError):
        load_profile("x")
    (tmp_path / "y.yaml").write_text("role: y\nversion: 1\nprompt: planner.md\ntools: [terminal]\n")
    with pytest.raises(ValidationError):
        load_profile("y")


def test_bind_sets_runtime_policy() -> None:
    original = load_profile("implementer")
    bound = original.bind(writable=("src/**",), protected=("gradlew*",), commands=(("./gradlew",),))
    assert (bound.writable, bound.protected, bound.commands) == (("src/**",), ("gradlew*",), (("./gradlew",),))
    assert (original.writable, original.protected, original.commands) == ((), (), ())
    assert isinstance(bound, AgentProfile)


def _reviewer(**extra: object) -> AgentProfile:
    tools = ("file_editor", "glob", "grep", "submit_review")
    return AgentProfile.model_validate(
        {"role": "r", "version": 1, "prompt": "planner.md", "tools": tools, "read_only": True, **extra}
    )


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
    for role in ("planner", "test_writer", "implementer"):
        assert "ask_human" in load_profile(role).tools, role
        assert "If the request is ambiguous" in load_profile(role).system_text(), role
    assert "ask_human" not in load_profile("reviewer").tools
    bound = load_profile("planner").bind(writable=(), protected=(), commands=(), question_output="/s/q.json")
    assert bound.question_output == "/s/q.json"
