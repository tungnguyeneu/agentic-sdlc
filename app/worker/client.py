"""ControlPlaneClient: the worker's only way to talk to the control plane (architecture §9).

Implementations: in-process (dev, app/launcher/inprocess_client.py) and HTTP (Docker/Kubernetes, M8).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.states import RunStatus, Stage


@dataclass(frozen=True)
class JobSpec:
    run_id: int
    job_id: int
    work_item_id: int
    repository_url: str
    base_branch: str
    run_branch: str
    request_text: str
    entry_stage: Stage
    config: Mapping[str, Any]


@dataclass(frozen=True)
class StageReport:
    stage: Stage
    passed: bool
    summary: str | None = None
    checkpoint_sha: str | None = None


class ControlPlaneClient(Protocol):
    def get_job(self, run_id: int) -> JobSpec: ...

    def stage_started(self, run_id: int, stage: Stage) -> None: ...

    def stage_finished(self, run_id: int, report: StageReport) -> None: ...

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None: ...

    def heartbeat(self, run_id: int) -> None: ...

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None: ...
