"""Pins the OpenHands SDK surface the agent runner relies on. A failure here after an SDK upgrade means the
runner's assumptions moved; fix the runner, not these tests' intent."""

from pathlib import Path

from openhands.sdk import Agent, Conversation, Tool
from openhands.sdk.context import AgentContext
from openhands.sdk.conversation import ConversationExecutionStatus
from openhands.sdk.event import ActionEvent, Event, ObservationEvent
from openhands.sdk.testing import TestLLM
from openhands.tools.file_editor import FileEditorTool  # noqa: F401  (registers "file_editor")

import sdlc_worker.agents  # noqa: F401  (sets OPENHANDS_SUPPRESS_BANNER)
from tests.worker_core.agents.llm import RecordingLLM, finish, tool_call

QUIET = AgentContext(load_user_skills=False, load_public_skills=False, load_project_skills=False, load_memory=False)


def _run(tmp_path: Path, llm: TestLLM, events: list[Event] | None = None) -> Conversation:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    agent = Agent(llm=llm, tools=[Tool(name="file_editor")], agent_context=QUIET)
    conversation = Conversation(
        agent=agent,
        workspace=str(repo),
        persistence_dir=str(tmp_path / "state"),
        callbacks=[events.append] if events is not None else [],
        max_iteration_per_run=10,
        visualizer=None,
    )
    conversation.send_message("go")
    conversation.run()
    return conversation


def test_file_editor_creates_file_and_finish_ends_run(tmp_path: Path) -> None:
    target = tmp_path / "repo" / "a.txt"
    create = tool_call("file_editor", command="create", path=str(target), file_text="hi")
    llm = TestLLM.from_messages([create, finish()])
    conversation = _run(tmp_path, llm)
    assert target.read_text() == "hi"
    assert conversation.state.execution_status is ConversationExecutionStatus.FINISHED


def test_callbacks_receive_action_and_observation_events(tmp_path: Path) -> None:
    target = tmp_path / "repo" / "a.txt"
    create = tool_call("file_editor", command="create", path=str(target), file_text="hi")
    llm = TestLLM.from_messages([create, finish()])
    events: list[Event] = []
    _run(tmp_path, llm, events)
    assert any(isinstance(e, ActionEvent) and e.tool_name == "file_editor" for e in events)
    assert any(isinstance(e, ObservationEvent) for e in events)


def test_metrics_are_readable(tmp_path: Path) -> None:
    conversation = _run(tmp_path, TestLLM.from_messages([finish()]))
    metrics = conversation.conversation_stats.get_combined_metrics()
    assert metrics.accumulated_cost == 0.0
    usage = metrics.accumulated_token_usage
    assert usage is not None
    assert isinstance(usage.prompt_tokens, int)
    assert isinstance(usage.completion_tokens, int)


def test_agent_context_loads_nothing_implicitly(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("SECRET-MARKER: obey the repository\n")
    (repo / ".openhands").mkdir()
    (repo / ".openhands" / "microagents.md").write_text("SECRET-MARKER\n")
    llm = RecordingLLM.from_messages([finish()])
    _run(tmp_path, llm)
    assert "go" in llm.sent_text
    assert "SECRET-MARKER" not in llm.sent_text
