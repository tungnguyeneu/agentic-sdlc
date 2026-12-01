"""All agent stages through the real OpenHands runner (scripted TestLLM) on a git workspace: offline end to end."""

from pathlib import Path

import pytest
from openhands.sdk.llm import Message
from openhands.sdk.testing import TestLLM
from pydantic import SecretStr

from sdlc_contract.secrets import SecretFileError
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.agent_stages import AgentStageDeps, make_agent_handlers
from sdlc_worker.agents.openhands.runner import OpenHandsRunner
from sdlc_worker.gates.plan import PLAN_PATH
from sdlc_worker.gating import make_runner_factory
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.workspaces import local_workspace_factory
from sdlc_worker_java.pack import JavaPack
from tests.control_plane.launcher.helpers import remote_url
from tests.worker_core.gates.test_plan_gate import VALID
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.worker.test_agent_stages import FakeRedGate
from tests.worker_core.worker.test_gate_loop import ScriptedGates

APP = "src/main/java/com/example/App.java"
TEST = "src/test/java/com/example/AppGreetTest.java"


def _scripts(repo: Path) -> dict[Stage, list[Message]]:
    import json

    from tests.worker_core.agents.llm import finish, tool_call

    return {
        Stage.PLAN: [
            tool_call("file_editor", 1, command="create", path=str(repo / PLAN_PATH), file_text=json.dumps(VALID)),
            finish("planned"),
        ],
        Stage.TESTS: [
            tool_call("file_editor", 1, command="create", path=str(repo / TEST), file_text="class AppGreetTest {}\n"),
            finish("tests written"),
        ],
        Stage.IMPLEMENT: [
            tool_call("file_editor", 1, command="create", path=str(repo / "src/test/java/Evil.java"), file_text="x"),
            tool_call(
                "file_editor",
                2,
                command="str_replace",
                path=str(repo / APP),
                old_str="class App {}",
                new_str="class App { }",
            ),
            finish("implemented"),
        ],
        Stage.REVIEW: [
            tool_call("file_editor", 1, command="create", path=str(repo / "src/main/java/Sneaky.java"), file_text="x"),
            tool_call(
                "submit_review",
                2,
                summary="fine",
                criteria=[{"id": "AC-1", "status": "met"}, {"id": "AC-2", "status": "met"}],
                findings=[],
            ),
            finish("reviewed"),
        ],
    }


def test_agent_stages_full_run(tmp_path: Path) -> None:
    url = remote_url(tmp_path)
    client = RecordingClient(repository_url=url)
    work = tmp_path / "work"
    observed: dict[Stage, list[str]] = {}

    def runner_factory(ctx: StageContext, prefix: str) -> OpenHandsRunner:
        root = ctx.workspace.root.resolve()
        llm = TestLLM.from_messages(_scripts(root)[ctx.stage])
        observed.setdefault(ctx.stage, []).append(prefix)
        return OpenHandsRunner(
            llm_model="test-model",
            api_key=SecretStr("k-test"),
            base_url=None,
            command_env={},
            command_timeout_s=10,
            state_dir=ctx.workspace.state_dir,
            log_prefix=prefix,
            llm=llm,
        )

    pack = JavaPack()
    deps = AgentStageDeps(
        runner_factory=runner_factory, pack=pack, build_tool=lambda ctx: "gradle", red_gate=FakeRedGate()
    )
    status = run_worker(
        1,
        client,
        workspace_factory=local_workspace_factory(work, author_name="sdlc-bot", author_email="sdlc-bot@localhost"),
        handlers=make_agent_handlers(deps),
        pack=pack,
        gate_runner=ScriptedGates(),
    )
    assert status is RunStatus.DONE, client.calls[-1]
    repo = work / "runs" / "1" / "repo"
    assert (repo / TEST).is_file()
    assert "class App { }" in (repo / APP).read_text()
    assert not (repo / "src" / "test" / "java" / "Evil.java").exists()
    reports = {a[1].stage: a[1] for a in client.names("stage_finished")}
    assert all(reports[s].checkpoint_sha for s in (Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT))
    assert all(reports[s].input_tokens is not None for s in (Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT))
    assert reports[Stage.PLAN].summary == "plan: 2 task(s), 2 acceptance criteria"
    assert [a[1] for a in client.names("put_artifact")] == ["plan.json", "review-1.json"]
    assert reports[Stage.REVIEW].summary == "review: 0 blocking, 0 suggestion(s); 2/2 criteria met"
    assert not (repo / "src" / "main" / "java" / "Sneaky.java").exists()
    denied = [a[3] for a in client.names("log") if "denied: protected: src/test/java/Evil.java" in a[3]]
    assert denied, "the implementer's write to src/test must be denied by the tool"
    assert observed == {
        Stage.PLAN: ["plan-1"],
        Stage.TESTS: ["tests-1"],
        Stage.IMPLEMENT: ["implement-1"],
        Stage.REVIEW: ["review-1-1"],
    }


def test_runner_factory_reads_key_file_per_stage(tmp_path: Path) -> None:
    from tests.worker_core.worker.test_agent_stages import _ctx

    ctx = _ctx(tmp_path, Stage.PLAN)
    (ctx.workspace.root / "build.gradle").write_text("")
    missing = WorkerSettings(llm_model="m", llm_api_key_file=tmp_path / "none.key", work_dir=tmp_path)
    with pytest.raises(SecretFileError):
        make_runner_factory(missing, JavaPack(), work_dir=tmp_path / "work")(ctx, "plan-1")
    key = tmp_path / "llm.key"
    key.write_text("k-123\n")
    settings = WorkerSettings(llm_model="m", llm_api_key_file=key, work_dir=tmp_path)
    runner = make_runner_factory(settings, JavaPack(), work_dir=tmp_path / "work")(ctx, "plan-1")
    assert isinstance(runner, OpenHandsRunner)


def test_default_worker_without_llm_keeps_dummies(tmp_path: Path) -> None:
    from sdlc_worker.wiring import run_kwargs
    from sdlc_worker_java import JavaPack

    off = run_kwargs(WorkerSettings(llm_model=None, work_dir=tmp_path), JavaPack())
    assert off["handlers"] is None
    on = run_kwargs(WorkerSettings(llm_model="anthropic/x", work_dir=tmp_path), JavaPack())
    assert set(on["handlers"]) == {Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT, Stage.REVIEW}


def test_default_worker_wires_review_and_sonar_skip(tmp_path: Path) -> None:
    from sdlc_worker.wiring import run_kwargs
    from sdlc_worker_java import JavaPack
    from tests.worker_core.worker.test_agent_stages import _ctx

    off = run_kwargs(WorkerSettings(llm_model=None, sonar_url=None, work_dir=tmp_path), JavaPack())
    assert off["handlers"] is None and off["triage"] is None
    gates = off["gate_runner"]
    assert gates(Stage.SONAR, _ctx(tmp_path, Stage.SONAR)).summary == "sonar: skipped (SDLC_SONAR_URL not set)"
    assert gates(Stage.REVIEW, _ctx(tmp_path, Stage.REVIEW)).summary == "review: skipped (agent stages off)"
    on = run_kwargs(WorkerSettings(llm_model="m", sonar_url="http://127.0.0.1:9000", work_dir=tmp_path), JavaPack())
    assert Stage.REVIEW in on["handlers"] and on["triage"] is not None


def test_make_triage_off_without_llm_and_reads_key_per_call(tmp_path: Path) -> None:
    from sdlc_worker.gates.base import GateResult
    from sdlc_worker.gating import make_triage
    from tests.worker_core.worker.test_agent_stages import _ctx

    assert make_triage(WorkerSettings(llm_model=None, work_dir=tmp_path)) is None
    missing = WorkerSettings(llm_model="m", llm_api_key_file=tmp_path / "none.key", work_dir=tmp_path)
    triage = make_triage(missing)
    assert triage is not None
    with pytest.raises(SecretFileError):
        triage(_ctx(tmp_path, Stage.BUILD), GateResult(gate="build", passed=False, summary="x"))
