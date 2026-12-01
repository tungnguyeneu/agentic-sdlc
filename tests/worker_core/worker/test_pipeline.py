from pathlib import Path
from typing import Any

import pytest

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.states import PIPELINE, RunStatus, Stage
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.workspace.base import Workspace
from tests.worker_core.worker.fakes import FakeWorkspace, RecordingClient


@pytest.fixture
def factory(tmp_path: Path) -> Any:
    def make(job: JobSpec) -> Workspace:
        return FakeWorkspace(tmp_path / "repo")

    return make


def test_runs_all_stages_and_finishes_done(factory: Any) -> None:
    client = RecordingClient()
    assert run_worker(1, client, workspace_factory=factory) is RunStatus.DONE
    assert client.calls[0] == ("get_job", (1,))
    assert [a[1] for a in client.names("stage_started")] == list(PIPELINE)
    finished = [a[1] for a in client.names("stage_finished")]
    assert all(r.passed for r in finished)
    assert len(client.names("heartbeat")) == 9
    assert ("log", (1, Stage.BUILD, "info", "dummy stage build")) in client.calls
    assert client.calls[-1] == ("finish_run", (1, RunStatus.DONE, None))
    per_stage = [n for n, _ in client.calls[1:6]]
    assert per_stage == ["messages", "heartbeat", "stage_started", "log", "stage_finished"]  # mailbox first (M9)
    assert len(client.names("messages")) == 9


def test_entry_stage_skips_earlier_stages(factory: Any) -> None:
    client = RecordingClient(entry_stage=Stage.IMPLEMENT)
    run_worker(1, client, workspace_factory=factory)
    started = [a[1] for a in client.names("stage_started")]
    assert started[0] is Stage.IMPLEMENT
    assert len(started) == 7


def _boom(ctx: StageContext) -> StageReport:
    raise ValueError("boom")


def test_handler_exception_fails_run(factory: Any) -> None:
    client = RecordingClient()
    assert run_worker(1, client, workspace_factory=factory, handlers={Stage.BUILD: _boom}) is RunStatus.FAILED
    last_report = client.names("stage_finished")[-1][1]
    assert last_report == StageReport(stage=Stage.BUILD, passed=False, summary="ValueError: boom")
    assert client.names("stage_started")[-1][1] is Stage.BUILD
    assert client.calls[-1] == ("finish_run", (1, RunStatus.FAILED, "ValueError: boom"))


def _red(ctx: StageContext) -> StageReport:
    return StageReport(stage=ctx.stage, passed=False, summary="tests red")


def test_failed_report_stops_pipeline(factory: Any) -> None:
    client = RecordingClient()
    assert run_worker(1, client, workspace_factory=factory, handlers={Stage.TESTS: _red}) is RunStatus.FAILED
    assert client.names("stage_started")[-1][1] is Stage.TESTS
    assert client.calls[-1] == ("finish_run", (1, RunStatus.FAILED, "tests red"))
