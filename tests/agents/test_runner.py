from pathlib import Path

from openhands.sdk.llm import LLM
from openhands.sdk.testing import TestLLM
from pydantic import SecretStr

from app.agents.base import AgentEvent
from app.agents.openhands.runner import OpenHandsRunner
from app.agents.profiles import AgentProfile, load_profile
from app.gates.process import build_env
from tests.agents.llm import finish, tool_call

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
    profile = load_profile("implementer").bind(writable=("**",), protected=(), commands=())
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
    assert (tmp_path / "state" / "conversations" / "implement-1").is_dir()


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
