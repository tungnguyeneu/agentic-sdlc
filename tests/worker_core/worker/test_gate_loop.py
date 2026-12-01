import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.gates.base import GateResult
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.workspace.base import Workspace
from tests.worker_core.worker.fakes import FakeWorkspace, RecordingClient

GATES = (Stage.BUILD, Stage.STYLE, Stage.COVERAGE, Stage.REVIEW, Stage.SONAR)
FULL = [Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT, *GATES, Stage.PR]


class ScriptedGates:
    """Per stage, the results to return in order; once a script runs out, the gate passes."""

    def __init__(self, script: Mapping[Stage, Sequence[bool]] | None = None, *, always_fail: Stage | None = None):
        self._script = {stage: list(results) for stage, results in (script or {}).items()}
        self._always_fail = always_fail
        self.contexts: list[StageContext] = []

    def __call__(self, stage: Stage, ctx: StageContext) -> GateResult:
        self.contexts.append(ctx)
        queue = self._script.get(stage, [])
        passed = queue.pop(0) if queue else stage is not self._always_fail
        if passed:
            return GateResult(gate=stage.value, passed=True, summary=f"{stage}: ok")
        return GateResult(
            gate=stage.value,
            passed=False,
            summary=f"{stage}: 1 violation(s)",
            feedback_md=f"## {stage} failed\n\n- detail\n",
        )


@pytest.fixture
def factory(tmp_path: Path) -> Any:
    def make(job: JobSpec) -> Workspace:
        return FakeWorkspace(tmp_path / "repo")

    return make


def _started(client: RecordingClient) -> list[Stage]:
    return [args[1] for args in client.names("stage_started")]


def _artifacts(client: RecordingClient) -> dict[str, str]:
    return {args[1]: args[2].decode() for args in client.names("put_artifact")}


def test_all_gates_pass_done(factory: Any) -> None:
    client = RecordingClient()
    gates = ScriptedGates()
    assert run_worker(1, client, workspace_factory=factory, gate_runner=gates) is RunStatus.DONE
    assert _started(client) == FULL
    assert client.calls[-1] == ("finish_run", (1, RunStatus.DONE, None))
    assert _artifacts(client) == {}
    build_report = next(a[1] for a in client.names("stage_finished") if a[1].stage is Stage.BUILD)
    assert (build_report.passed, build_report.summary) == (True, "build: ok")


def test_gate_failure_loops_to_implement(factory: Any) -> None:
    client = RecordingClient()
    gates = ScriptedGates({Stage.BUILD: [False]})
    assert run_worker(1, client, workspace_factory=factory, gate_runner=gates) is RunStatus.DONE
    assert _started(client) == [
        Stage.PLAN,
        Stage.TESTS,
        Stage.IMPLEMENT,
        Stage.BUILD,
        Stage.IMPLEMENT,
        *GATES,
        Stage.PR,
    ]
    failed = [a[1] for a in client.names("stage_finished") if not a[1].passed]
    assert failed == [StageReport(stage=Stage.BUILD, passed=False, summary="build: 1 violation(s)")]
    artifacts = _artifacts(client)
    assert list(artifacts) == ["feedback-1.md"]
    assert artifacts["feedback-1.md"].startswith("# Feedback 1\n")
    assert "## build failed" in artifacts["feedback-1.md"]
    # The gate's second run is attempt 2; the run base never moves.
    build_contexts = [c for c in gates.contexts if c.stage is Stage.BUILD]
    assert [c.attempt for c in build_contexts] == [1, 2]
    assert build_contexts[0].base_sha == build_contexts[1].base_sha == "0" * 40


def test_implement_gets_feedback(factory: Any) -> None:
    seen: list[str | None] = []

    def implement(ctx: StageContext) -> StageReport:
        seen.append(ctx.feedback)
        return StageReport(stage=ctx.stage, passed=True)

    client = RecordingClient()
    run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers={Stage.IMPLEMENT: implement},
        gate_runner=ScriptedGates({Stage.STYLE: [False]}),
    )
    assert seen[0] is None
    assert seen[1] is not None and seen[1].startswith("# Feedback 1")
    assert len(seen) == 2


def test_retry_cap_escalates(factory: Any) -> None:
    client = RecordingClient(config={"retry_caps": {"style": 1}})
    gates = ScriptedGates(always_fail=Stage.STYLE)
    status = run_worker(1, client, workspace_factory=factory, gate_runner=gates, human=None)
    assert status is RunStatus.ESCALATED  # without a human loop the worker ends (pre-M6 behaviour)
    assert _started(client).count(Stage.STYLE) == 2
    assert client.calls[-1] == ("finish_run", (1, RunStatus.ESCALATED, "style: 1 violation(s)"))
    assert list(_artifacts(client)) == ["feedback-1.md", "feedback-2.md"]
    assert _started(client)[-1] is Stage.STYLE


def test_global_budget_escalates(factory: Any) -> None:
    client = RecordingClient(config={"retry_caps": {"build": 5, "global": 2}})
    gates = ScriptedGates(always_fail=Stage.BUILD)
    assert run_worker(1, client, workspace_factory=factory, gate_runner=gates) is RunStatus.ESCALATED
    assert _started(client).count(Stage.BUILD) == 3
    assert client.calls[-1][1][1] is RunStatus.ESCALATED


def test_gate_runner_exception_fails_run(factory: Any) -> None:
    def broken(stage: Stage, ctx: StageContext) -> GateResult:
        raise RuntimeError("no build tool detected")

    client = RecordingClient()
    assert run_worker(1, client, workspace_factory=factory, gate_runner=broken) is RunStatus.FAILED
    assert client.calls[-1] == ("finish_run", (1, RunStatus.FAILED, "RuntimeError: no build tool detected"))
    assert _artifacts(client) == {}


def test_entry_after_implement_loops_back_to_implement(factory: Any) -> None:
    client = RecordingClient(entry_stage=Stage.BUILD)
    run_worker(1, client, workspace_factory=factory, gate_runner=ScriptedGates({Stage.BUILD: [False]}))
    assert _started(client)[:3] == [Stage.BUILD, Stage.IMPLEMENT, Stage.BUILD]


def test_invalid_repo_config_fails_setup(factory: Any) -> None:
    client = RecordingClient(config={"coverage": {"threshold": 5}})
    assert run_worker(1, client, workspace_factory=factory, gate_runner=ScriptedGates()) is RunStatus.FAILED
    status, error = client.calls[-1][1][1:]
    assert status is RunStatus.FAILED
    assert error.startswith("workspace setup failed: InvalidRepoConfig")
    assert client.names("stage_started") == []


def test_heartbeat_continues_during_long_stage(factory: Any) -> None:
    """A gate command can run for many minutes; the dispatcher must keep seeing heartbeats meanwhile."""

    def slow_gates(stage: Stage, ctx: StageContext) -> GateResult:
        if stage is Stage.BUILD:
            time.sleep(0.5)
        return GateResult(gate=stage.value, passed=True, summary="ok")

    client = RecordingClient()
    assert (
        run_worker(1, client, workspace_factory=factory, gate_runner=slow_gates, heartbeat_interval_s=0.05)
        is RunStatus.DONE
    )
    names = [name for name, _ in client.calls]
    build_started = next(i for i, (n, a) in enumerate(client.calls) if n == "stage_started" and a[1] is Stage.BUILD)
    build_finished = next(
        i for i, (n, a) in enumerate(client.calls) if n == "stage_finished" and a[1].stage is Stage.BUILD
    )
    assert names[build_started:build_finished].count("heartbeat") >= 3
    assert names[-1] == "finish_run"
    assert "heartbeat" not in names[names.index("finish_run") :]


def test_gate_runner_skips_sonar_without_url(tmp_path: Path) -> None:
    from sdlc_contract.states import Stage
    from sdlc_control_plane.core.settings import Settings
    from sdlc_worker.gating import make_gate_runner
    from sdlc_worker_java.pack import JavaPack
    from tests.worker_core.worker.test_agent_stages import _ctx

    settings = Settings(_env_file=None, sonar_url=None, work_dir=tmp_path)
    run = make_gate_runner(JavaPack(), work_dir=tmp_path, java_home=None, settings=settings)
    result = run(Stage.SONAR, _ctx(tmp_path, Stage.SONAR))
    assert (result.passed, result.summary) == (True, "sonar: skipped (SDLC_SONAR_URL not set)")


def test_gate_runner_skips_review(tmp_path: Path) -> None:
    from sdlc_contract.states import Stage
    from sdlc_worker.gating import make_gate_runner
    from sdlc_worker_java.pack import JavaPack
    from tests.worker_core.worker.test_agent_stages import _ctx

    run = make_gate_runner(JavaPack(), work_dir=tmp_path, java_home=None)
    result = run(Stage.REVIEW, _ctx(tmp_path, Stage.REVIEW))
    assert (result.passed, result.summary) == (True, "review: skipped (agent stages off)")
