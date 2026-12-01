import json
from pathlib import Path

import pytest
from openhands.sdk.llm import LLM
from openhands.sdk.testing import TestLLM
from pydantic import SecretStr

from sdlc_worker.agents.base import AgentEvent, InboxNote
from sdlc_worker.agents.openhands.runner import OpenHandsRunner
from sdlc_worker.agents.profiles import AgentProfile
from sdlc_worker.gates.process import build_env
from tests.worker_core.agents.llm import finish, tool_call
from tests.worker_core.agents.test_profiles import load_profile

SECRET = "k-SECRET"


def _runner(tmp_path: Path, llm: LLM) -> OpenHandsRunner:
    return OpenHandsRunner(
        llm_model="test-model",
        api_key=SecretStr(SECRET),
        base_url=None,
        command_env=build_env(home=tmp_path / "state", java_home=None, extra={}),
        command_timeout_s=10,
        state_dir=tmp_path / "state",
        log_prefix="implement-1",
        llm=llm,
    )


def _profile(max_iterations: int = 20) -> AgentProfile:
    profile = load_profile("implement").bind(
        writable=("**",), protected=(), commands=(), question_output="/nonexistent/question.json"
    )
    return profile.model_copy(update={"max_iterations": max_iterations})


def _repo(tmp_path: Path) -> Path:
    repo = (tmp_path / "repo").resolve()
    repo.mkdir(exist_ok=True)
    return repo


def test_runner_finished_with_usage(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    llm = TestLLM.from_messages(
        [tool_call("file_editor", command="create", path=str(repo / "a.txt"), file_text="a"), finish("all done")]
    )
    events: list[AgentEvent] = []
    result = _runner(tmp_path, llm).run(_profile(), "do it", repo, events.append)
    assert result.status == "finished"
    assert result.final_message == "all done"
    assert result.error is None
    assert isinstance(result.usage.input_tokens, int) and isinstance(result.usage.output_tokens, int)
    assert result.usage.cost_usd == 0.0
    assert (repo / "a.txt").read_text() == "a"
    assert {e.kind for e in events} >= {"action", "observation"}
    assert not (tmp_path / "state" / "conversations").exists()


def test_runner_maps_llm_error(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    result = _runner(tmp_path, TestLLM.from_messages([RuntimeError("rate limited")])).run(
        _profile(), "do it", repo, lambda e: None
    )
    assert result.status == "error"
    assert result.error is not None and "rate limited" in result.error


def test_runner_max_iterations(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    views = [tool_call("file_editor", n, command="view", path=str(repo)) for n in range(1, 6)]
    result = _runner(tmp_path, TestLLM.from_messages(views)).run(_profile(max_iterations=2), "x", repo, lambda e: None)
    assert result.status == "max_iterations"


def test_events_redact_secret(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    llm = TestLLM.from_messages(
        [tool_call("file_editor", command="create", path=str(repo / "a.txt"), file_text=f"key={SECRET}"), finish()]
    )
    events: list[AgentEvent] = []
    _runner(tmp_path, llm).run(_profile(), "x", repo, events.append)
    assert events
    assert all(SECRET not in e.text for e in events)
    assert any("***" in e.text for e in events)


def test_events_are_truncated(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    llm = TestLLM.from_messages(
        [tool_call("file_editor", command="create", path=str(repo / "a.txt"), file_text="x" * 5000), finish()]
    )
    events: list[AgentEvent] = []
    _runner(tmp_path, llm).run(_profile(), "x", repo, events.append)
    assert max(len(e.text) for e in events) <= 2000
    assert any(e.text.endswith("…") for e in events)


def test_runner_llm_uses_configured_prices(tmp_path: Path) -> None:
    """Providers LiteLLM has no price for (e.g. OpenRouter's newest models) get their price from settings."""
    runner = OpenHandsRunner(
        llm_model="openrouter/anthropic/claude-sonnet-5.5",
        api_key=SecretStr(SECRET),
        base_url=None,
        command_env={},
        command_timeout_s=10,
        state_dir=tmp_path,
        log_prefix="plan-1",
        input_cost_per_mtok=2.0,
        output_cost_per_mtok=10.0,
    )
    llm = runner._make_llm(_profile())
    assert llm.model == "openrouter/anthropic/claude-sonnet-5.5"
    assert llm.input_cost_per_token == 2.0 / 1_000_000
    assert llm.output_cost_per_token == 10.0 / 1_000_000
    unpriced = OpenHandsRunner(
        llm_model="m",
        api_key=SecretStr(SECRET),
        base_url=None,
        command_env={},
        command_timeout_s=10,
        state_dir=tmp_path,
        log_prefix="plan-1",
    )._make_llm(_profile())
    assert (unpriced.input_cost_per_token, unpriced.output_cost_per_token) == (None, None)


def test_secret_never_written_to_state_dir(tmp_path: Path) -> None:
    """The SDK's on-disk event store is not redacted, so conversations are not persisted at all (rule 4)."""
    repo = _repo(tmp_path)
    (repo / "config.txt").write_text(f"key={SECRET}\n")
    llm = TestLLM.from_messages([tool_call("file_editor", command="view", path=str(repo / "config.txt")), finish()])
    _runner(tmp_path, llm).run(_profile(), "x", repo, lambda e: None)
    leaked = [p for p in (tmp_path / "state").rglob("*") if p.is_file() and SECRET.encode() in p.read_bytes()]
    assert leaked == []


def test_reviewer_cannot_write_in_conversation(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    out = tmp_path / "state" / "review-1-1.json"
    profile = AgentProfile.model_validate(
        {
            "role": "reviewer",
            "version": 1,
            "tools": ("file_editor", "glob", "grep", "submit_review"),
            "read_only": True,
        }
    ).bind(writable=("**",), protected=(), commands=(), review_output=str(out), criteria_ids=("AC-1",))
    criteria = [{"id": "AC-1", "status": "met", "evidence": "ATest.ok"}]
    llm = TestLLM.from_messages(
        [
            tool_call("file_editor", 1, command="create", path=str(repo / "src/main/X.java"), file_text="x"),
            tool_call("submit_review", 2, summary="fine", criteria=criteria, findings=[]),
            finish("reviewed"),
        ]
    )
    events: list[AgentEvent] = []
    result = _runner(tmp_path, llm).run(profile, "review", repo, events.append)
    assert result.status == "finished"
    assert not (repo / "src/main/X.java").exists()
    assert any("denied: not allowed in this stage" in e.text for e in events if e.kind == "observation")
    assert '"AC-1"' in out.read_text()


def test_ask_human_in_conversation(tmp_path: Path) -> None:
    """The planner's ask_human call goes through the SDK and records the question outside the repository."""
    repo = _repo(tmp_path)
    out = tmp_path / "state" / "question-plan-1.json"
    profile = load_profile("plan").bind(writable=("**",), protected=(), commands=(), question_output=str(out))
    llm = TestLLM.from_messages(
        [tool_call("ask_human", 1, question="Which port?", options=["8080", "9090"]), finish("asked")]
    )
    events: list[AgentEvent] = []
    result = _runner(tmp_path, llm).run(profile, "plan", repo, events.append)
    assert result.status == "finished"
    assert json.loads(out.read_text()) == {"question": "Which port?", "options": ["8080", "9090"]}
    assert any("question recorded; call finish" in e.text for e in events if e.kind == "observation")


def test_runner_injects_info_between_turns(tmp_path: Path) -> None:
    from tests.worker_core.agents.llm import RecordingLLM

    repo = _repo(tmp_path)
    llm = RecordingLLM.from_messages([tool_call("glob", pattern="*"), finish("noted")])
    polls: list[float] = []
    sent: list[str] = []
    notes = [[InboxNote("use UTC", lambda: sent.append("use UTC"))]]

    def inbox() -> list[InboxNote]:
        polls.append(0.0)
        return notes.pop(0) if notes else []

    runner = _runner(tmp_path, llm)
    runner._clock = lambda: 100.0  # a frozen clock: at most one poll in any 2 s
    result = runner.run(_profile(), "do it", repo, lambda e: None, inbox=inbox)
    assert result.status == "finished", result.error
    requests = llm.requests
    assert len(requests) == 2
    assert "## Note from a human" not in requests[0]
    assert "## Note from a human" in requests[1] and "use UTC" in requests[1]
    assert len(polls) == 1
    assert sent == ["use UTC"]


def test_runner_does_not_report_a_note_it_never_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run raises before the note reaches the conversation (the pause had not landed when the LLM failed):
    `sent` is never called, so the worker keeps the note for a later stage."""
    from openhands.sdk.conversation.impl.local_conversation import LocalConversation

    monkeypatch.setattr(LocalConversation, "pause", lambda self: None)
    repo = _repo(tmp_path)
    llm = TestLLM.from_messages([tool_call("glob", pattern="*")])  # then exhausted: the run errors
    sent: list[str] = []

    def inbox() -> list[InboxNote]:
        return [InboxNote("use UTC", lambda: sent.append("use UTC"))]

    result = _runner(tmp_path, llm).run(_profile(), "do it", repo, lambda e: None, inbox=inbox)
    assert result.status == "error"
    assert sent == []


def test_runner_without_inbox_unchanged(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    llm = TestLLM.from_messages([tool_call("glob", pattern="*"), finish("done")])
    assert _runner(tmp_path, llm).run(_profile(), "do it", repo, lambda e: None).status == "finished"


def test_runner_inbox_error_is_ignored(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    llm = TestLLM.from_messages([tool_call("glob", pattern="*"), finish("done")])

    def inbox() -> list[InboxNote]:
        raise RuntimeError("control plane hiccup")

    result = _runner(tmp_path, llm).run(_profile(), "do it", repo, lambda e: None, inbox=inbox)
    assert result.status == "finished"
