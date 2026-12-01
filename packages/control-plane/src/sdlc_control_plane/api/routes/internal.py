"""Internal API for workers in containers (architecture §9; M8 design decision 1).

One route per `ControlPlaneClient` method, each delegating to the in-process client, which holds the logic. Every call
needs the run-scoped bearer token of that run, and the run must not have ended.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from sdlc_contract.errors import RunEnded
from sdlc_contract.mailbox import MessageType
from sdlc_contract.states import InvalidTransition, RunStatus, Stage
from sdlc_contract.version import CONTRACT_VERSION
from sdlc_contract.wire import job_to_json, mail_to_json, reply_to_json, report_from_json, request_from_json
from sdlc_control_plane.api.schemas import MAX_ID
from sdlc_control_plane.api.worker_api import WorkerApi
from sdlc_control_plane.core.approvals import NotPending
from sdlc_control_plane.core.runs import InvalidToken, NotFound, RunService
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.scm.base import ScmError


def contract_version(x_sdlc_contract: Annotated[str | None, Header()] = None) -> None:
    """Every worker call names its contract version; another major gets 426 with both versions."""
    if x_sdlc_contract is None:
        raise HTTPException(
            status_code=426, detail=f"worker contract version missing; this control plane speaks {CONTRACT_VERSION}"
        )
    if x_sdlc_contract.strip().split(".", 1)[0] != str(CONTRACT_VERSION):
        spoken = x_sdlc_contract.strip()[:20]
        raise HTTPException(
            status_code=426, detail=f"worker speaks contract {spoken}; this control plane speaks {CONTRACT_VERSION}"
        )


router = APIRouter(prefix="/internal/v1/runs/{run_id}", tags=["internal"], dependencies=[Depends(contract_version)])
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_LOG_LINES = 500
MAX_WAIT_S = 30


def _check(run_id: int, request: Request, authorization: str | None) -> int:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="run token required")
    try:
        with session_scope(request.app.state.session_factory) as s:
            RunService(s).check_worker_token(run_id, token)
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
    return _check(run_id, request, authorization)


RunDep = Annotated[int, Depends(worker_run)]


def _client(request: Request) -> WorkerApi:
    api: WorkerApi = request.app.state.worker_api
    return api


ClientDep = Annotated[WorkerApi, Depends(_client)]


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
