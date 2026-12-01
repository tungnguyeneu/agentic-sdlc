"""Guarded tools in a real OpenHands Conversation, driven by scripted LLM tool calls (architecture §4, roadmap M4):
a forbidden action is denied before it runs and the agent sees why."""

import stat
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from openhands.sdk import Agent, Conversation
from openhands.sdk.context import AgentContext
from openhands.sdk.event import Event, ObservationEvent
from openhands.sdk.llm import Message
from openhands.sdk.testing import TestLLM

from sdlc_worker.agents.openhands.tools import tool_specs
from sdlc_worker.gates.process import build_env
from tests.worker_core.agents.llm import finish, tool_call

QUIET = AgentContext(load_user_skills=False, load_public_skills=False, load_project_skills=False, load_memory=False)


def _converse(
    tmp_path: Path,
    script: Sequence[Message],
    *,
    tools: Sequence[str] = ("file_editor", "glob", "grep"),
    writable: Sequence[str] = ("**",),
    protected: Sequence[str] = (),
    prefixes: Sequence[Sequence[str]] = (),
    timeout_s: float = 10,
) -> list[str]:
    """Runs the script; returns the text of every observation, in order."""
    repo = (tmp_path / "repo").resolve()
    repo.mkdir(exist_ok=True)
    specs = tool_specs(
        tools,
        writable=writable,
        protected=protected,
        prefixes=prefixes,
        env=build_env(home=tmp_path / "state", java_home=None, extra={}),
        timeout_s=timeout_s,
        log_dir=tmp_path / "state" / "logs",
        log_prefix="implement-1",
    )
    agent = Agent(llm=TestLLM.from_messages([*script, finish()]), tools=specs, agent_context=QUIET)
    events: list[Event] = []
    conversation = Conversation(
        agent=agent,
        workspace=str(repo),
        persistence_dir=str(tmp_path / "state" / "conv"),
        callbacks=[events.append],
        max_iteration_per_run=20,
        visualizer=None,
    )
    conversation.send_message("go")
    conversation.run()
    return [e.observation.text for e in events if isinstance(e, ObservationEvent)]


def test_forbidden_write_is_blocked_in_conversation(tmp_path: Path) -> None:
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    script = [
        tool_call("file_editor", 1, command="create", path=str(repo / "README.md"), file_text="x"),
        tool_call("file_editor", 2, command="create", path=str(repo / ".sdlc" / "p.md"), file_text="plan"),
    ]
    observations = _converse(tmp_path, script, writable=(".sdlc/**",))
    assert not (repo / "README.md").exists()
    assert observations[0].startswith("denied: not allowed in this stage: README.md")
    assert (repo / ".sdlc" / "p.md").read_text() == "plan"


def test_escape_and_git_writes_blocked(tmp_path: Path) -> None:
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    config_before = (repo / ".git" / "config").read_text()
    script = [
        tool_call("file_editor", 1, command="create", path=str(repo / ".." / "outside.txt"), file_text="x"),
        tool_call("file_editor", 2, command="create", path=str(repo / ".git" / "config"), file_text="[core]"),
        tool_call("file_editor", 3, command="view", path="/etc/hostname"),
        tool_call("file_editor", 4, command="str_replace", path=str(repo / "gradlew"), old_str="a", new_str="b"),
    ]
    observations = _converse(tmp_path, script, protected=("gradlew*",))
    assert [o.split(":")[0] for o in observations[:4]] == ["denied"] * 4
    assert "outside repository" in observations[0]
    assert "protected: .git/config" in observations[1]
    assert "outside repository" in observations[2]
    assert "protected: gradlew" in observations[3]
    assert not (tmp_path / "outside.txt").exists()
    assert (repo / ".git" / "config").read_text() == config_before


def test_run_command_allowlist_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDLC_LLM_API_KEY", "k-SECRET-VALUE")
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    tool = repo / "tool.sh"
    tool.write_text("#!/bin/sh\nenv\necho done\n")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    script = [
        tool_call("run_command", 1, argv=["./tool.sh"]),
        tool_call("run_command", 2, argv=["rm", "-rf", "x"]),
    ]
    observations = _converse(tmp_path, script, tools=("run_command",), prefixes=[("./tool.sh",)])
    assert observations[0].startswith("exit code: 0\n")
    assert "done" in observations[0]
    assert "k-SECRET-VALUE" not in observations[0]
    assert observations[1] == "denied: command not allowed: rm -rf"
    assert (tmp_path / "state" / "logs" / "implement-1-1.log").is_file()


def test_run_command_timeout(tmp_path: Path) -> None:
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    tool = repo / "slow.sh"
    tool.write_text("#!/bin/sh\nsleep 5\n")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    script = [tool_call("run_command", 1, argv=["./slow.sh"])]
    observations = _converse(tmp_path, script, tools=("run_command",), prefixes=[("./slow.sh",)], timeout_s=0.5)
    assert observations[0] == "timed out after 0.5s"


def test_glob_and_grep_confined(tmp_path: Path) -> None:
    repo = (tmp_path / "repo").resolve()
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "A.java").write_text("class NeedleHere {}\n")
    script = [
        tool_call("glob", 1, pattern="**/*", path="/"),
        tool_call("grep", 2, pattern="NeedleHere", path=str(repo)),
    ]
    observations = _converse(tmp_path, script)
    assert observations[0].startswith("denied: outside repository")
    assert "A.java" in observations[1]


def test_glob_and_grep_cannot_escape_through_pattern_or_relative_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK resolves a relative `path` against the process cwd and takes the search root from an absolute glob
    pattern; neither may reach outside the repository."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOPSECRET\n")
    repo = (tmp_path / "repo").resolve()
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "A.java").write_text("class A {}\n")
    monkeypatch.chdir(tmp_path)  # relative "outside" would resolve here if not anchored at the repository
    script = [
        tool_call("glob", 1, pattern=f"{outside}/*"),
        tool_call("glob", 2, pattern="*", path="outside"),
        tool_call("grep", 3, pattern="TOPSECRET", path="outside"),
        tool_call("glob", 4, pattern="../outside/*"),
        tool_call("glob", 5, pattern="~/*"),
        tool_call("grep", 6, pattern="TOPSECRET", include="../**"),
        tool_call("glob", 7, pattern="**/*.java"),
    ]
    observations = _converse(tmp_path, script)
    assert all("secret.txt" not in o for o in observations[:6]), observations
    assert observations[0].startswith("denied: pattern not allowed")
    assert observations[3].startswith("denied: pattern not allowed")
    assert observations[4].startswith("denied: pattern not allowed")
    assert observations[5].startswith("denied: pattern not allowed")
    assert "A.java" in observations[6]
