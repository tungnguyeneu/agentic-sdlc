"""Test-only ControlPlaneClient that records every call."""

from collections.abc import Mapping
from typing import Any

from app.core.states import RunStatus, Stage
from app.worker.client import JobSpec, StageReport


class RecordingClient:
    def __init__(self, entry_stage: Stage = Stage.PLAN, config: Mapping[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.job = JobSpec(
            run_id=1,
            job_id=1,
            work_item_id=1,
            repository_url="file:///r.git",
            base_branch="main",
            request_text="add x",
            entry_stage=entry_stage,
            config=config or {},
        )

    def get_job(self, run_id: int) -> JobSpec:
        self.calls.append(("get_job", (run_id,)))
        return self.job

    def stage_started(self, run_id: int, stage: Stage) -> None:
        self.calls.append(("stage_started", (run_id, stage)))

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        self.calls.append(("stage_finished", (run_id, report)))

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        self.calls.append(("log", (run_id, stage, level, text)))

    def heartbeat(self, run_id: int) -> None:
        self.calls.append(("heartbeat", (run_id,)))

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        self.calls.append(("finish_run", (run_id, status, error)))

    def names(self, method: str) -> list[tuple[Any, ...]]:
        return [args for name, args in self.calls if name == method]
