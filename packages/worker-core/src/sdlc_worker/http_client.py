"""ControlPlaneClient over HTTP, for workers in containers (architecture §9; M8 design decision 3).

Authenticated with the run-scoped token read from a file. Log lines are batched, and exact secret values are
redacted before they leave the worker (architecture §12.2). Only connection errors (the request never reached the
server) are retried: a state change is never sent twice.
"""

import copy
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

import httpx

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.errors import RunEnded
from sdlc_contract.human import HumanReply, HumanRequest
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.states import RunStatus, Stage
from sdlc_contract.wire import job_from_json, mail_from_json, reply_from_json, report_to_json, request_to_json
from sdlc_worker.gates.secrets import MIN_SECRET_LENGTH

REDACTED = "[redacted]"
BATCH_LINES = 50
FLUSH_S = 1.0
BACKOFF_S = (0.5, 1.0)
MAX_WAIT_S = 30.0


class ControlPlaneError(Exception):
    """The control plane refused a call. The message carries the status and its detail, never the token."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"control plane answered {status}: {detail}")
        self.status = status
        self.detail = detail


def redact(text: str, secrets: Iterable[str]) -> str:
    for value in secrets:
        if len(value) >= MIN_SECRET_LENGTH:
            text = text.replace(value, REDACTED)
    return text


class HttpControlPlaneClient:
    def __init__(
        self,
        base_url: str,
        run_id: int,
        token_file: Path,
        *,
        http: httpx.Client | None = None,
        secret_values: Sequence[str] = (),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        token = token_file.read_text().strip()
        if not token:
            raise ValueError(f"run token file is empty: {token_file}")
        self._owned = http is None
        self._http = http or httpx.Client(base_url=base_url.rstrip("/"), timeout=60)
        self._prefix = f"/internal/runs/{run_id}"
        self._headers = {"Authorization": f"Bearer {token}"}
        self._secrets = [s for s in (*secret_values, token) if len(s) >= MIN_SECRET_LENGTH]
        self._sleep = sleep
        self._buffer: list[dict[str, Any]] = []
        self._first_buffered: float | None = None
        # The pipeline heartbeats from a second thread while the main thread logs: one lock for the buffer and
        # its flush, so no line is lost or sent out of order.
        self._log_lock = threading.RLock()

    def _request(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> httpx.Response:
        for attempt in range(len(BACKOFF_S) + 1):
            try:
                if timeout is not None:
                    kwargs["timeout"] = timeout  # only when set: the test client rejects httpx's default marker
                response = self._http.request(method, self._prefix + path, headers=self._headers, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if attempt == len(BACKOFF_S):
                    raise
                self._sleep(BACKOFF_S[attempt])
                continue
            if response.status_code >= 400:
                try:
                    detail = str(response.json().get("detail", ""))
                except ValueError:
                    detail = response.text[:500]
                raise ControlPlaneError(response.status_code, redact(detail, self._secrets))
            return response
        raise AssertionError("unreachable")

    def _flush(self) -> None:
        with self._log_lock:
            if not self._buffer:
                return
            lines, self._buffer, self._first_buffered = self._buffer, [], None
            self._request("POST", "/logs", json=lines)

    def get_job(self, run_id: int) -> JobSpec:
        self._flush()
        return job_from_json(self._request("GET", "/job").json())

    def stage_started(self, run_id: int, stage: Stage) -> None:
        self._flush()
        self._request("POST", f"/stages/{stage.value}/start")

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        self._flush()
        self._request("POST", f"/stages/{report.stage.value}/finish", json=report_to_json(report))

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        line = {"stage": stage.value if stage else None, "level": level, "text": redact(text, self._secrets)}
        with self._log_lock:
            self._buffer.append(line)
            now = time.monotonic()
            if self._first_buffered is None:
                self._first_buffered = now
            if len(self._buffer) >= BATCH_LINES or now - self._first_buffered >= FLUSH_S:
                self._flush()

    def heartbeat(self, run_id: int) -> None:
        try:
            self._flush()
            self._request("POST", "/heartbeat")
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Gone after the retries: a restart (or a dead control plane). The run is resumable, not failed.
            raise RunEnded(RunStatus.INTERRUPTED, "control plane unreachable") from exc

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        self._flush()
        response = self._request("PUT", f"/artifacts/{name}", content=content)
        return int(response.json()["version"])

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        self._flush()
        error = redact(error, self._secrets) if error is not None else None
        self._request("POST", "/finish", json={"status": status.value, "error": error})

    def request_human(self, run_id: int, request: HumanRequest) -> int:
        self._flush()
        return int(self._request("POST", "/human-requests", json=request_to_json(request)).json()["id"])

    def _long_poll(self, method: str, path: str, wait: float, **kwargs: Any) -> httpx.Response:
        """A call that may wait on the server: a stopping or unreachable control plane interrupts the run."""
        try:
            return self._request(method, path, timeout=wait + 10, **kwargs)
        except ControlPlaneError as exc:
            if exc.status == 503:
                raise RunEnded(RunStatus.INTERRUPTED, "control plane stopping") from exc
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise RunEnded(RunStatus.INTERRUPTED, "control plane unreachable") from exc

    def human_reply(self, run_id: int, request_id: int, *, wait_s: float) -> HumanReply:
        self._flush()
        wait = min(max(wait_s, 0.0), MAX_WAIT_S)
        response = self._long_poll("GET", f"/human-requests/{request_id}", wait, params={"wait": wait})
        return reply_from_json(response.json())

    def messages(self, run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        self._flush()
        wait = min(max(wait_s, 0.0), MAX_WAIT_S)
        params = {"types": ",".join(sorted(t.value for t in types)), "wait": wait}
        return [mail_from_json(m) for m in self._long_poll("GET", "/messages", wait, params=params).json()]

    def settle_message(self, run_id: int, message_id: int, *, applied: bool, note: str) -> None:
        self._flush()
        self._request("POST", f"/messages/{message_id}", json={"applied": applied, "note": redact(note, self._secrets)})

    def set_paused(self, run_id: int, paused: bool) -> None:
        self._flush()
        self._request("POST", "/pause", json={"paused": paused})

    def next_run(self, run_id: int, *, wait_s: float) -> int | None:
        self._flush()
        wait = min(max(wait_s, 0.0), MAX_WAIT_S)
        for attempt in range(len(BACKOFF_S) + 1):
            try:
                found = self._long_poll("POST", "/next", wait, json={"wait": wait}).json()["run_id"]
            except RunEnded:
                return None  # the control plane is going away: the idle worker ends
            except (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError):
                if attempt == len(BACKOFF_S):
                    raise
                # The reply was lost; the control plane may have claimed a run for this token. Asking again returns
                # that run (until it starts a stage), so it is not left RUNNING without a worker.
                wait = 0.0
                self._sleep(BACKOFF_S[attempt])
                continue
            return None if found is None else int(found)
        raise AssertionError("unreachable")

    def for_run(self, run_id: int) -> "HttpControlPlaneClient":
        """A client for the run `next_run` claimed: the same token (the control plane moved it) and connection."""
        self._flush()
        other = copy.copy(self)
        other._owned = False  # the connection stays this client's to close
        other._prefix = f"/internal/runs/{run_id}"
        other._buffer, other._first_buffered, other._log_lock = [], None, threading.RLock()
        return other

    def open_pr(self, run_id: int, *, title: str, body: str) -> str | None:
        self._flush()
        url = self._request("POST", "/pr", json={"title": title, "body": body}).json()["url"]
        return None if url is None else str(url)

    def close(self) -> None:
        try:
            self._flush()
        finally:
            if self._owned:
                self._http.close()
