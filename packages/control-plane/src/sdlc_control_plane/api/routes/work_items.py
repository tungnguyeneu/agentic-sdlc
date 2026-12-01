"""Work items API (architecture §7): the jobs of a work item, follow-up jobs and the mailbox."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path
from sqlalchemy import select

from sdlc_contract.states import Stage
from sdlc_control_plane.api.deps import SessionDep, SettingsDep
from sdlc_control_plane.api.routes.runs import choose_launcher, to_run_out
from sdlc_control_plane.api.schemas import MAX_ID, FollowUpIn, JobOut, MessageIn, MessageOut, RunOut, WorkItemOut
from sdlc_control_plane.core.mailbox_service import MailboxService, NoActiveRun
from sdlc_control_plane.core.runs import JobQueued, NotFound, RunService
from sdlc_control_plane.db.models import Job, Run, WorkItem

router = APIRouter(prefix="/api/work-items", tags=["work-items"])
WorkItemId = Annotated[int, Path(ge=1, le=MAX_ID)]
NOT_FOUND = "work item not found"


def _work_item(session: SessionDep, work_item_id: int) -> WorkItem:
    work_item = session.get(WorkItem, work_item_id)
    if work_item is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return work_item


@router.get("/{work_item_id}")
def get_work_item(work_item_id: WorkItemId, session: SessionDep) -> WorkItemOut:
    work_item = _work_item(session, work_item_id)
    jobs = list(session.scalars(select(Job).where(Job.work_item_id == work_item_id).order_by(Job.id)))
    runs: dict[int, list[int]] = {job.id: [] for job in jobs}
    for run_id, job_id in session.execute(
        select(Run.id, Run.job_id).where(Run.job_id.in_(list(runs))).order_by(Run.id)
    ):
        runs[job_id].append(run_id)
    return WorkItemOut(
        id=work_item.id,
        repository_id=work_item.repository_id,
        base_branch=work_item.base_branch,
        branch=work_item.branch,
        pr_url=work_item.pr_url,
        jobs=[
            JobOut(
                id=job.id,
                kind=job.kind,
                request_text=job.request_text,
                entry_stage=job.entry_stage,
                status=job.status,
                created_at=job.created_at,
                run_ids=runs[job.id],
            )
            for job in jobs
        ],
    )


@router.post("/{work_item_id}/jobs", status_code=201)
def create_follow_up(work_item_id: WorkItemId, body: FollowUpIn, session: SessionDep, settings: SettingsDep) -> RunOut:
    """A follow-up job: continues the work item's branch and PR. 409 while another job of the work item is queued."""
    launcher = choose_launcher(settings, body.launcher)
    try:
        run = RunService(session).create_follow_up(
            work_item_id,
            request_text=body.request_text,
            entry_stage=Stage(body.entry_stage),
            actor=settings.local_user,
            launcher=launcher,
        )
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=NOT_FOUND) from exc
    except JobQueued as exc:
        raise HTTPException(status_code=409, detail="the work item already has a queued job") from exc
    return to_run_out(run)


@router.get("/{work_item_id}/messages")
def list_messages(work_item_id: WorkItemId, session: SessionDep) -> list[MessageOut]:
    _work_item(session, work_item_id)
    return [MessageOut.model_validate(m) for m in MailboxService(session).list(work_item_id)]


@router.post("/{work_item_id}/messages", status_code=201)
def post_message(work_item_id: WorkItemId, body: MessageIn, session: SessionDep, settings: SettingsDep) -> MessageOut:
    """Post to the work item's mailbox; the active run (or the next one) reads it at a stage boundary."""
    try:
        message = MailboxService(session).post(work_item_id, body.type, body.body, actor=settings.local_user)
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=NOT_FOUND) from exc
    except NoActiveRun as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return MessageOut.model_validate(message)
