"""Worker pipeline: runs the stages of one run in order (architecture §3).

M1 stages are dummies that only log. Stage order is deterministic code, never an LLM decision.
"""

from collections.abc import Callable, Mapping

from app.core.states import RunStatus, Stage, stages_from
from app.worker.client import ControlPlaneClient, JobSpec, StageReport

StageHandler = Callable[[JobSpec, Stage, ControlPlaneClient], StageReport]


def dummy_stage(job: JobSpec, stage: Stage, client: ControlPlaneClient) -> StageReport:
    client.log(job.run_id, stage, "info", f"dummy stage {stage}")
    return StageReport(stage=stage, passed=True)


def run_worker(
    run_id: int, client: ControlPlaneClient, handlers: Mapping[Stage, StageHandler] | None = None
) -> RunStatus:
    """Run every stage from the job's entry stage. Client errors propagate to the launcher."""
    handlers = handlers or {}
    job = client.get_job(run_id)
    for stage in stages_from(job.entry_stage):
        client.heartbeat(run_id)
        client.stage_started(run_id, stage)
        handler = handlers.get(stage, dummy_stage)
        try:
            report = handler(job, stage, client)
        except Exception as exc:
            report = StageReport(stage=stage, passed=False, summary=f"{type(exc).__name__}: {exc}")
        client.stage_finished(run_id, report)
        if not report.passed:
            client.finish_run(run_id, RunStatus.FAILED, error=report.summary)
            return RunStatus.FAILED
    client.finish_run(run_id, RunStatus.DONE)
    return RunStatus.DONE
