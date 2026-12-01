"""HttpControlPlaneClient: the worker's client in a container (M8 design decision 3)."""

import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import create_app
from app.core.approvals import ApprovalService
from app.core.runs import RunService
from app.core.settings import Settings
from app.db.models import LogLine
from app.db.session import session_scope
from sdlc_contract.errors import RunEnded
from sdlc_contract.human import Decision, HumanDecision, HumanRequest, RequestKind, RequestStatus
from sdlc_contract.states import TERMINAL, RunStatus, Stage
from sdlc_worker.http_client import ControlPlaneError, HttpControlPlaneClient, redact
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import run_worker
from sdlc_worker.workspaces import local_workspace_factory
from tests.launcher.helpers import claimed_run, remote_url

SECRET = "s3cr3t-value-123"


def _app(sqlite_url: str, factory: sessionmaker[Session], tmp: Path, **extra: object) -> TestClient:
    settings = Settings(
        _env_file=None,
        database_url=sqlite_url,
        dispatcher_enabled=False,
        work_dir=tmp / "cp",
        **extra,  # type: ignore[arg-type]
    )
    return TestClient(create_app(settings, factory))


def _client(
    factory: sessionmaker[Session], rid: int, tmp: Path, http: httpx.Client, **kw: object
) -> HttpControlPlaneClient:
    with session_scope(factory) as s:
        token = RunService(s).issue_worker_token(rid)
    token_file = tmp / f"token-{rid}"
    token_file.write_text(token + "\n")
    return HttpControlPlaneClient("http://testserver", rid, token_file, http=http, **kw)  # type: ignore[arg-type]


def test_pipeline_over_http(sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    from app.core.queue import claim_run
    from tests.launcher.helpers import queue_run

    rid = queue_run(session_factory, remote_url(tmp_path))
    with session_scope(session_factory) as s:
        claim_run(s, rid)
    api = _app(sqlite_url, session_factory, tmp_path)
    client = _client(session_factory, rid, tmp_path, api)
    done = threading.Event()

    def approve_all() -> None:
        while not done.is_set():
            with session_scope(session_factory) as s:
                for row in ApprovalService(s).list(RequestStatus.PENDING, rid, 10):
                    ApprovalService(s).decide(row.id, HumanDecision(Decision.APPROVE), actor="me")
            time.sleep(0.05)

    threading.Thread(target=approve_all, daemon=True).start()
    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    try:
        status = run_worker(rid, client, workspace_factory=factory, human=HumanLoop(poll_s=0.05))
    finally:
        done.set()
        client.close()
    assert status is RunStatus.DONE
    with session_scope(session_factory) as s:
        run = RunService(s).get_run(rid)
        assert run.status == RunStatus.DONE
        assert len(run.stage_results) == 9
        assert s.scalars(select(LogLine).where(LogLine.run_id == rid)).first() is not None


def test_http_client_redacts_secrets_in_logs(
    sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    rid = claimed_run(session_factory)
    client = _client(
        session_factory, rid, tmp_path, _app(sqlite_url, session_factory, tmp_path), secret_values=(SECRET, "short")
    )
    token = (tmp_path / f"token-{rid}").read_text().strip()
    client.log(rid, Stage.BUILD, "info", f"token is {SECRET} and {token}; short stays")
    client.close()
    with session_scope(session_factory) as s:
        texts = list(s.scalars(select(LogLine.text).where(LogLine.run_id == rid)))
    assert texts == ["token is [redacted] and [redacted]; short stays"]
    assert redact("a short b", ["short"]) == "a short b"  # values under 8 characters are not secrets


def _recording(responses: dict[str, httpx.Response] | None = None):  # type: ignore[no-untyped-def]
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path.rsplit('/', 1)[-1]}")
        return (responses or {}).get(request.url.path.rsplit("/", 1)[-1], httpx.Response(200, json={}))

    return seen, httpx.Client(base_url="http://cp", transport=httpx.MockTransport(handler))


def _token_file(tmp: Path) -> Path:
    path = tmp / "token"
    path.write_text("t0k3n-abcdefgh\n")
    return path


def test_log_batching(tmp_path: Path) -> None:
    seen, http = _recording()
    client = HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=http)
    for i in range(3):
        client.log(1, None, "info", f"line {i}")
    assert seen == []
    client.heartbeat(1)
    assert seen == ["POST logs", "POST heartbeat"]
    for i in range(50):
        client.log(1, None, "info", f"line {i}")
    assert seen[-1] == "POST logs"  # a full batch is sent at once


def test_http_client_retries_connect_errors_only(tmp_path: Path) -> None:
    attempts: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        if len(attempts) <= 2:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={})

    sleeps: list[float] = []
    http = httpx.Client(base_url="http://cp", transport=httpx.MockTransport(flaky))
    client = HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=http, sleep=sleeps.append)
    client.heartbeat(1)
    assert len(attempts) == 3 and sleeps == [0.5, 1.0]

    _, failing = _recording({"heartbeat": httpx.Response(500, json={"detail": "boom"})})
    with pytest.raises(ControlPlaneError) as err:
        HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=failing).heartbeat(1)
    assert (err.value.status, err.value.detail) == (500, "boom")
    assert "t0k3n" not in str(err.value)

    timeouts: list[str] = []

    def slow(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.url.path)
        raise httpx.ReadTimeout("slow", request=request)

    http = httpx.Client(base_url="http://cp", transport=httpx.MockTransport(slow))
    with pytest.raises(httpx.ReadTimeout):
        HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=http).finish_run(1, RunStatus.DONE)
    assert len(timeouts) == 1  # it may have reached the server: never sent twice


def test_human_reply_long_poll(sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    client = _client(session_factory, rid, tmp_path, _app(sqlite_url, session_factory, tmp_path))
    req_id = client.request_human(rid, HumanRequest(RequestKind.PLAN, Stage.PLAN, "plan", (Decision.APPROVE,)))

    def decide() -> None:
        time.sleep(0.5)
        with session_scope(session_factory) as s:
            ApprovalService(s).decide(req_id, HumanDecision(Decision.APPROVE), actor="me")

    threading.Thread(target=decide).start()
    reply = client.human_reply(rid, req_id, wait_s=2)
    assert reply.status is RequestStatus.DECIDED and reply.decision is not None
    assert reply.decision.decision is Decision.APPROVE

    _, stopping = _recording({"1": httpx.Response(503, json={"detail": "control plane stopping"})})
    with pytest.raises(RunEnded) as ended:
        HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=stopping).human_reply(1, 1, wait_s=1)
    assert ended.value.status is RunStatus.INTERRUPTED


_ = TERMINAL


def test_unreachable_control_plane_while_waiting_interrupts(tmp_path: Path) -> None:
    """During a restart the listener is gone: the worker ends INTERRUPTED (resumable), not with a crash."""

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    http = httpx.Client(base_url="http://cp", transport=httpx.MockTransport(down))
    client = HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=http, sleep=lambda _: None)
    for call in (lambda: client.heartbeat(1), lambda: client.human_reply(1, 1, wait_s=1)):
        with pytest.raises(RunEnded) as ended:
            call()
        assert ended.value.status is RunStatus.INTERRUPTED


def test_log_buffer_is_thread_safe(tmp_path: Path) -> None:
    received: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/logs"):
            import json as _json

            received.extend(line["text"] for line in _json.loads(request.content))
        time.sleep(0.0005)
        return httpx.Response(200, json={})

    http = httpx.Client(base_url="http://cp", transport=httpx.MockTransport(handler))
    client = HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=http)
    stop = threading.Event()

    def beat() -> None:
        while not stop.is_set():
            client.heartbeat(1)

    thread = threading.Thread(target=beat)
    thread.start()
    for i in range(3000):
        client.log(1, None, "info", f"line {i}")
    stop.set()
    thread.join()
    client.close()
    assert sorted(received, key=lambda t: int(t.split()[1])) == [f"line {i}" for i in range(3000)]
    assert received == [f"line {i}" for i in range(3000)]  # in order, too


def test_http_mailbox_pause_next_round_trip(
    sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    from app.core.mailbox_service import MailboxService
    from sdlc_contract.mailbox import MessageType

    rid = claimed_run(session_factory)
    api = _app(sqlite_url, session_factory, tmp_path, worker_idle_s=60)
    client = _client(session_factory, rid, tmp_path, api)
    with session_scope(session_factory) as s:
        wi = RunService(s).get_run(rid).job.work_item_id
        MailboxService(s).post(wi, MessageType.INFO, "use UTC", actor="me")
    (mail,) = client.messages(rid, types=frozenset({MessageType.INFO, MessageType.PAUSE}), wait_s=1)
    assert (mail.type, mail.body, mail.sender) == (MessageType.INFO, "use UTC", "me")
    client.settle_message(rid, mail.id, applied=False, note="no agent stage ran after it")
    client.set_paused(rid, True)
    with session_scope(session_factory) as s:
        assert RunService(s).get_run(rid).status == RunStatus.PAUSED
    client.set_paused(rid, False)
    client.finish_run(rid, RunStatus.DONE)
    assert client.next_run(rid, wait_s=0) is None
    with session_scope(session_factory) as s:
        follow = RunService(s).create_follow_up(wi, request_text="more", actor="me").id
    assert client.next_run(rid, wait_s=1) == follow
    following = client.for_run(follow)
    assert following.get_job(follow).run_id == follow
    following.finish_run(follow, RunStatus.CANCELLED, "cancelled by me")
    with session_scope(session_factory) as s:
        assert RunService(s).get_run(follow).status == RunStatus.CANCELLED


def test_http_next_run_survives_a_lost_reply(
    sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """The control plane claimed the follow-up but the reply never arrived: asking again returns the same run, so it
    is not left RUNNING for a worker that gave up."""
    rid = claimed_run(session_factory)
    api = _app(sqlite_url, session_factory, tmp_path, worker_idle_s=60)
    lost: list[str] = []

    class LoseFirstNextReply(TestClient):
        def request(self, method: str, url: httpx._types.URLTypes, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
            response = super().request(method, url, **kwargs)
            if str(url).endswith("/next") and not lost:
                lost.append(str(url))
                raise httpx.ReadError("connection reset")
            return response

    http = LoseFirstNextReply(api.app)
    client = _client(session_factory, rid, tmp_path, http, sleep=lambda s: None)
    client.finish_run(rid, RunStatus.DONE)
    with session_scope(session_factory) as s:
        wi = RunService(s).get_run(rid).job.work_item_id
        follow = RunService(s).create_follow_up(wi, request_text="more", actor="me").id
    assert client.next_run(rid, wait_s=0) == follow
    assert lost == [f"/internal/runs/{rid}/next"]


def test_http_messages_interrupted_when_stopping(tmp_path: Path) -> None:
    from sdlc_contract.mailbox import MessageType

    _, stopping = _recording({"messages": httpx.Response(503, json={"detail": "control plane stopping"})})
    client = HttpControlPlaneClient("http://cp", 1, _token_file(tmp_path), http=stopping)
    with pytest.raises(RunEnded):
        client.messages(1, types=frozenset({MessageType.RESUME}), wait_s=1)
