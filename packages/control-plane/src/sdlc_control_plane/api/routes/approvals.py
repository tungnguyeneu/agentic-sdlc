"""Approvals API: the inbox of human requests and the decision endpoint (architecture §6). No login in V1."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query

from sdlc_contract.human import Decision, HumanDecision, InlineComment, RequestStatus, allowed_reentry
from sdlc_contract.states import Stage
from sdlc_control_plane.api.deps import SessionDep, SettingsDep
from sdlc_control_plane.api.schemas import MAX_ID, ApprovalOut, ArtifactRef, DecisionIn
from sdlc_control_plane.core.approvals import ApprovalService, InvalidDecision, NotPending, to_request
from sdlc_control_plane.core.runs import NotFound
from sdlc_control_plane.db.models import ApprovalRequest

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
ApprovalId = Annotated[int, Path(ge=1, le=MAX_ID)]


def to_approval_out(row: ApprovalRequest) -> ApprovalOut:
    request = to_request(row)
    reentry = {o.value: list(allowed_reentry(request.kind, o, request.stage)) for o in request.options}
    data = row.decision_data or {}
    return ApprovalOut(
        id=row.id,
        run_id=row.run_id,
        stage=request.stage,
        kind=request.kind,
        status=RequestStatus(row.status),
        summary=request.summary,
        options=list(request.options),
        allowed_reentry={k: v for k, v in reentry.items() if v},
        artifacts=[ArtifactRef(name=n, version=v) for n, v in request.artifacts],
        checkpoint_sha=request.checkpoint_sha,
        suggested_reentry=request.suggested_reentry,
        question=request.question,
        choices=list(request.choices),
        requested_at=row.requested_at,
        expires_at=row.expires_at,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        decision=Decision(row.decision) if row.decision else None,
        comment=row.comment,
        reentry_stage=Stage(row.reentry_stage) if row.reentry_stage else None,
        inline_comments=list(data.get("inline_comments", [])),
        plan=data.get("plan"),
        answer=data.get("answer"),
    )


@router.get("")
def list_approvals(
    session: SessionDep,
    status: RequestStatus | None = None,
    run_id: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ApprovalOut]:
    return [to_approval_out(row) for row in ApprovalService(session).list(status, run_id, limit)]


@router.get("/{approval_id}")
def get_approval(approval_id: ApprovalId, session: SessionDep) -> ApprovalOut:
    try:
        return to_approval_out(ApprovalService(session).get(approval_id))
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="approval not found") from exc


@router.post("/{approval_id}/decision")
def decide(approval_id: ApprovalId, body: DecisionIn, session: SessionDep, settings: SettingsDep) -> ApprovalOut:
    decision = HumanDecision(
        decision=body.decision,
        comment=body.comment,
        reentry_stage=body.reentry_stage,
        inline_comments=tuple(InlineComment(**c.model_dump()) for c in body.inline_comments),
        plan=body.plan,
        answer=body.answer,
        actor=settings.local_user,
    )
    try:
        row = ApprovalService(session).decide(approval_id, decision, actor=settings.local_user)
    except NotFound as exc:
        raise HTTPException(status_code=404, detail="approval not found") from exc
    except NotPending as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidDecision as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return to_approval_out(row)
