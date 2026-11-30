"""Worker pipeline: runs the stages of one run in order (architecture §3, §11).

Setup clones the repository and creates the run branch. After every stage, worker code stages the changes, runs the
diff gate against the last checkpoint and commits a checkpoint. Stage order is deterministic code, never an LLM.
M2 stages are dummies that write one file each.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from app.core.states import RunStatus, Stage, stages_from
from app.gates.diff import check_diff
from app.worker.client import ControlPlaneClient, JobSpec, StageReport
from app.workspace.base import Workspace

DEFAULT_ALLOWED: tuple[str, ...] = (".sdlc/**",)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StageContext:
    job: JobSpec
    stage: Stage
    client: ControlPlaneClient
    workspace: Workspace


StageHandler = Callable[[StageContext], StageReport]
WorkspaceFactory = Callable[[JobSpec], Workspace]


def dummy_stage(ctx: StageContext) -> StageReport:
    ctx.client.log(ctx.job.run_id, ctx.stage, "info", f"dummy stage {ctx.stage}")
    path = ctx.workspace.root / ".sdlc" / "dummy" / f"{ctx.stage}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"dummy {ctx.stage}\n")
    return StageReport(stage=ctx.stage, passed=True)


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _checkpoint(
    ws: Workspace,
    run_id: int,
    report: StageReport,
    checkpoint: str,
    allowed: Sequence[str],
    protected: Sequence[str],
) -> StageReport:
    ws.stage_all()
    gate = check_diff(ws, checkpoint, allowed=allowed, protected=protected)
    if not gate.passed:
        return StageReport(stage=report.stage, passed=False, summary="diff gate: " + "; ".join(gate.findings))
    sha = ws.commit_checkpoint(f"sdlc: {report.stage} checkpoint (run {run_id})")
    return replace(report, checkpoint_sha=sha)


def _reset(ws: Workspace, checkpoint: str) -> None:
    try:
        ws.reset_to(checkpoint)
    except Exception:
        logger.exception("could not reset workspace to %s", checkpoint)


def run_worker(
    run_id: int,
    client: ControlPlaneClient,
    *,
    workspace_factory: WorkspaceFactory,
    handlers: Mapping[Stage, StageHandler] | None = None,
    allowlists: Mapping[Stage, Sequence[str]] | None = None,
    protected: Sequence[str] = (),
) -> RunStatus:
    """Run every stage from the job's entry stage. Client errors propagate to the launcher."""
    handlers = handlers or {}
    allowlists = allowlists or {}
    job = client.get_job(run_id)
    try:
        ws = workspace_factory(job)
        ws.clone(job.repository_url, job.base_branch)
        ws.create_branch(job.run_branch)
        checkpoint = ws.head()
    except Exception as exc:
        error = f"workspace setup failed: {_error(exc)}"
        client.log(run_id, None, "error", error)
        client.finish_run(run_id, RunStatus.FAILED, error=error)
        return RunStatus.FAILED

    for stage in stages_from(job.entry_stage):
        client.heartbeat(run_id)
        client.stage_started(run_id, stage)
        handler = handlers.get(stage, dummy_stage)
        try:
            report = handler(StageContext(job=job, stage=stage, client=client, workspace=ws))
            if report.passed:
                report = _checkpoint(ws, run_id, report, checkpoint, allowlists.get(stage, DEFAULT_ALLOWED), protected)
        except Exception as exc:
            report = StageReport(stage=stage, passed=False, summary=_error(exc))
        if report.passed and report.checkpoint_sha is not None:
            checkpoint = report.checkpoint_sha
        else:
            _reset(ws, checkpoint)
        client.stage_finished(run_id, report)
        if not report.passed:
            client.finish_run(run_id, RunStatus.FAILED, error=report.summary)
            return RunStatus.FAILED
    client.finish_run(run_id, RunStatus.DONE)
    return RunStatus.DONE
