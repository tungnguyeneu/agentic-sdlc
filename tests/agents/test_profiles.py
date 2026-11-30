from pathlib import Path

import pytest
from pydantic import ValidationError

from app.agents import profiles
from app.agents.profiles import AgentProfile, load_profile


def test_load_shipped_profiles() -> None:
    planner = load_profile("planner")
    assert planner.role == "planner"
    assert planner.tools == ("file_editor", "glob", "grep")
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
