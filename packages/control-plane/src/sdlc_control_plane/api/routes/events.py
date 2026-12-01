"""Run logs and the run events stream (Server-Sent Events) for the UI (architecture §2; M7 design decision 1)."""

import json
import time
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Path, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.human import RequestStatus
from sdlc_contract.states import TERMINAL, RunStatus
from sdlc_control_plane.api.deps import SessionDep
from sdlc_control_plane.api.schemas import MAX_ID, LogLineOut
from sdlc_control_plane.db.models import ApprovalRequest, LogLine, Run
from sdlc_control_plane.db.session import session_scope

router = APIRouter(prefix="/api/runs", tags=["events"])
RunId = Annotated[int, Path(ge=1, le=MAX_ID)]
BATCH = 500
MAX_LOG_ID = 2**63 - 1
# A stream ends after this long and the browser reconnects (Last-Event-ID): uvicorn waits for open connections
# before it shuts down or reloads, so no stream may stay open for long.
MAX_STREAM_S = 30.0
RETRY_MS = 1000
ENDED = frozenset({*TERMINAL, RunStatus.PARKED})


def _line(row: LogLine) -> dict[str, Any]:
    return LogLineOut.model_validate(row).model_dump(mode="json")


def _state(session: Session, run: Run) -> dict[str, Any]:
    pending = session.scalar(
        select(ApprovalRequest.id)
        .where(ApprovalRequest.run_id == run.id, ApprovalRequest.status == RequestStatus.PENDING)
        .order_by(ApprovalRequest.id.desc())
    )
    return {
        "status": run.status,
        "current_stage": run.current_stage,
        "pending_approval_id": pending,
        "pr_url": run.job.work_item.pr_url,
    }


def _message(event: str, data: dict[str, Any], event_id: int | None = None) -> str:
    head = f"event: {event}\n" + (f"id: {event_id}\n" if event_id is not None else "")
    return head + f"data: {json.dumps(data)}\n\n"


def run_event_stream(
    factory: sessionmaker[Session],
    run_id: int,
    *,
    after: int,
    poll_s: float = 0.5,
    keepalive_s: float = 15,
    max_s: float = MAX_STREAM_S,
) -> Iterator[str]:
    """Log lines after `after`, and the run's state whenever it changes, until the run has ended (or is parked)
    and every line is sent, or `max_s` has passed (the browser then reconnects). A fresh session per poll: the
    stream never holds a transaction open."""
    yield f"retry: {RETRY_MS}\n\n"
    deadline = time.monotonic() + max_s
    last_id = min(after, MAX_LOG_ID)
    last_state: dict[str, Any] | None = None
    last_sent = time.monotonic()
    while True:
        with session_scope(factory) as s:
            run = s.get(Run, run_id)
            if run is None:
                return
            rows = s.scalars(
                select(LogLine).where(LogLine.run_id == run_id, LogLine.id > last_id).order_by(LogLine.id).limit(BATCH)
            ).all()
            lines = [(row.id, _line(row)) for row in rows]
            state = _state(s, run)
        for line_id, line in lines:
            yield _message("log", line, line_id)
            last_id = line_id
        changed = state != last_state
        if changed:
            yield _message("run", state)
            last_state = state
        if lines or changed:
            last_sent = time.monotonic()
        if len(lines) == BATCH:
            continue  # more lines are waiting: no sleep
        if RunStatus(state["status"]) in ENDED or time.monotonic() >= deadline:
            return
        if time.monotonic() - last_sent >= keepalive_s:
            yield ": keep-alive\n\n"
            last_sent = time.monotonic()
        time.sleep(poll_s)


def _run_exists(session: Session, run_id: int) -> None:
    if session.get(Run, run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")


@router.get("/{run_id}/logs")
def list_logs(
    run_id: RunId,
    session: SessionDep,
    after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> list[LogLineOut]:
    _run_exists(session, run_id)
    rows = session.scalars(
        select(LogLine).where(LogLine.run_id == run_id, LogLine.id > after).order_by(LogLine.id).limit(limit)
    )
    return [LogLineOut.model_validate(row) for row in rows]


@router.get("/{run_id}/events")
def run_events(
    run_id: RunId,
    request: Request,
    session: SessionDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    _run_exists(session, run_id)
    after = min(int(last_event_id), MAX_LOG_ID) if last_event_id and last_event_id.isdigit() else 0
    stream = run_event_stream(request.app.state.session_factory, run_id, after=after)
    return StreamingResponse(
        stream, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
