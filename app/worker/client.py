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
    stack: str = "java"
    build_tool: str | None = None
    autonomy: str = "supervised"  # repository.autonomy_level: which approvals the run asks for


@dataclass(frozen=True)
class StageReport:
    stage: Stage
    passed: bool
    summary: str | None = None
    checkpoint_sha: str | None = None
    input_tokens: int | None = None  # agent stages only (M4); None for code stages
    output_tokens: int | None = None
    cost_usd: float | None = None


class ControlPlaneClient(Protocol):
    def get_job(self, run_id: int) -> JobSpec: ...

    def stage_started(self, run_id: int, stage: Stage) -> None: ...

    def stage_finished(self, run_id: int, report: StageReport) -> None: ...

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None: ...

    def heartbeat(self, run_id: int) -> None: ...

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        """Store a run artifact (e.g. `feedback-1.md`) outside the repository; returns its version (1, 2, ...)."""
        ...

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        """`status` is DONE, FAILED or ESCALATED."""
        ...
