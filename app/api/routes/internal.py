"""Internal API for workers in containers (architecture §9; M8 design decision 1).

One route per `ControlPlaneClient` method, each delegating to the in-process client, which holds the logic. Every call
needs the run-scoped bearer token of that run, and the run must not have ended.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.api.schemas import MAX_ID
from app.core.approvals import NotPending
from app.core.runs import InvalidToken, NotFound, RunService
from app.db.session import session_scope
from app.launcher.inprocess_client import InProcessControlPlaneClient
from app.scm.base import ScmError
from sdlc_contract.errors import RunEnded
from sdlc_contract.mailbox import MessageType
from sdlc_contract.states import InvalidTransition, RunStatus, Stage
from sdlc_contract.wire import job_to_json, mail_to_json, reply_to_json, report_from_json, request_from_json

router = APIRouter(prefix="/internal/runs/{run_id}", tags=["internal"])
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_LOG_LINES = 500
MAX_WAIT_S = 30


def _check(
    run_id: int,
    request: Request,
    authorization: str | None,
    ended_ok: frozenset[RunStatus],
    ended_within: timedelta | None = None,
) -> int:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="run token required")
    try:
        with session_scope(request.app.state.session_factory) as s:
            RunService(s).check_worker_token(run_id, token, ended_ok=ended_ok, ended_within=ended_within)
    except InvalidToken as exc:
        raise HTTPException(status_code=401, detail="invalid run token") from exc
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail="run has ended") from exc
    return run_id


def worker_run(
    run_id: Annotated[int, Path(ge=1, le=MAX_ID)],
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> int:
    return _check(run_id, request, authorization, frozenset())


def done_worker_run(
    run_id: Annotated[int, Path(ge=1, le=MAX_ID)],
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> int:
    """For `/next` only: with idle reuse on, the worker of a run that ended DONE less than `worker_idle_s` ago may
    take the next job of its work item. With it off (the default) an ended run's token is dead."""
    idle_s = request.app.state.settings.worker_idle_s
    if idle_s <= 0:
        raise HTTPException(status_code=409, detail="run has ended (idle worker reuse is off)")
    return _check(run_id, request, authorization, frozenset({RunStatus.DONE}), timedelta(seconds=idle_s))


RunDep = Annotated[int, Depends(worker_run)]
DoneRunDep = Annotated[int, Depends(done_worker_run)]


def _client(request: Request) -> InProcessControlPlaneClient:
    client: InProcessControlPlaneClient = request.app.state.internal_client
    return client


ClientDep = Annotated[InProcessControlPlaneClient, Depends(_client)]


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (InvalidTransition, NotPending, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ScmError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RunEnded as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


class LogIn(BaseModel):
    stage: Stage | None = None
    level: str = Field(max_length=16)
    text: str


class FinishIn(BaseModel):
    status: RunStatus
    error: str | None = None


class PrIn(BaseModel):
    title: str
    body: str


class SettleIn(BaseModel):
    applied: bool
    note: str = Field("", max_length=20_000)


class PauseIn(BaseModel):
    paused: bool


class NextIn(BaseModel):
    wait: float = Field(0, ge=0, le=MAX_WAIT_S)


def _types(raw: str) -> frozenset[MessageType]:
    try:
        return frozenset(MessageType(t) for t in raw.split(",") if t)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"unknown message type in {raw!r}") from exc


@router.get("/job")
def get_job(run_id: RunDep, client: ClientDep) -> dict[str, Any]:
    with _errors():
        return job_to_json(client.get_job(run_id))


@router.post("/stages/{stage}/start")
def stage_started(run_id: RunDep, stage: Stage, client: ClientDep) -> dict[str, str]:
    with _errors():
        client.stage_started(run_id, stage)
    return {"status": "ok"}


@router.post("/stages/{stage}/finish")
def stage_finished(run_id: RunDep, stage: Stage, body: dict[str, Any], client: ClientDep) -> dict[str, str]:
    try:
        report = report_from_json(body)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"invalid stage report: {exc}") from exc
    if report.stage is not stage:
        raise HTTPException(status_code=422, detail=f"report is for {report.stage}, not {stage}")
    with _errors():
        client.stage_finished(run_id, report)
    return {"status": "ok"}


@router.post("/logs")
def log(
    run_id: RunDep, lines: Annotated[list[LogIn], Body(max_length=MAX_LOG_LINES)], client: ClientDep
) -> dict[str, int]:
    with _errors():
        for line in lines:
            client.log(run_id, line.stage, line.level, line.text)
    return {"count": len(lines)}


@router.post("/heartbeat")
def heartbeat(run_id: RunDep, client: ClientDep) -> dict[str, str]:
    with _errors():
        client.heartbeat(run_id)
    return {"status": "ok"}


@router.put("/artifacts/{name}")
async def put_artifact(run_id: RunDep, name: str, request: Request, client: ClientDep) -> dict[str, int]:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_ARTIFACT_BYTES:
        raise HTTPException(status_code=413, detail="artifact too large")
    content = await request.body()
    if len(content) > MAX_ARTIFACT_BYTES:
        raise HTTPException(status_code=413, detail="artifact too large")
    try:
        version = await run_in_threadpool(client.put_artifact, run_id, name, content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"version": version}


@router.post("/finish")
def finish_run(run_id: RunDep, body: FinishIn, client: ClientDep) -> dict[str, str]:
    with _errors():
        client.finish_run(run_id, body.status, body.error)
    return {"status": "ok"}


@router.post("/human-requests")
def request_human(run_id: RunDep, body: dict[str, Any], client: ClientDep) -> dict[str, int]:
    try:
        request = request_from_json(body)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"invalid request: {exc}") from exc
    with _errors():
        return {"id": client.request_human(run_id, request)}


@router.get("/human-requests/{request_id}")
def human_reply(
    run_id: RunDep,
    request_id: Annotated[int, Path(ge=1, le=MAX_ID)],
    client: ClientDep,
    wait: Annotated[float, Query(ge=0, le=MAX_WAIT_S)] = 0,
) -> dict[str, Any]:
    with _errors():
        return reply_to_json(client.human_reply(run_id, request_id, wait_s=wait))


@router.post("/pr")
def open_pr(run_id: RunDep, body: PrIn, client: ClientDep) -> dict[str, str | None]:
    with _errors():
        return {"url": client.open_pr(run_id, title=body.title, body=body.body)}


@router.get("/messages")
def messages(
    run_id: RunDep,
    client: ClientDep,
    types: Annotated[str, Query(max_length=200)],
    wait: Annotated[float, Query(ge=0, le=MAX_WAIT_S)] = 0,
) -> list[dict[str, Any]]:
    wanted = _types(types)
    with _errors():
        return [mail_to_json(m) for m in client.messages(run_id, types=wanted, wait_s=wait)]


@router.post("/messages/{message_id}")
def settle_message(
    run_id: RunDep, message_id: Annotated[int, Path(ge=1, le=MAX_ID)], body: SettleIn, client: ClientDep
) -> dict[str, str]:
    with _errors():
        client.settle_message(run_id, message_id, applied=body.applied, note=body.note)
    return {"status": "ok"}


@router.post("/pause")
def set_paused(run_id: RunDep, body: PauseIn, client: ClientDep) -> dict[str, str]:
    with _errors():
        client.set_paused(run_id, body.paused)
    return {"status": "ok"}


def _replayed_next(run_id: int, request: Request, authorization: str | None) -> int | None:
    """A repeated `/next` (the reply to the first was lost): the run this token was moved to, if not started yet."""
    if request.app.state.settings.worker_idle_s <= 0:
        return None
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    with session_scope(request.app.state.session_factory) as s:
        return RunService(s).replayed_claim(run_id, token)


@router.post("/next")
def next_run(
    run_id: Annotated[int, Path(ge=1, le=MAX_ID)],
    body: NextIn,
    request: Request,
    client: ClientDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, int | None]:
    replayed = _replayed_next(run_id, request, authorization)
    if replayed is not None:
        return {"run_id": replayed}
    done_worker_run(run_id, request, authorization)
    with _errors():
        return {"run_id": client.next_run(run_id, wait_s=body.wait)}
