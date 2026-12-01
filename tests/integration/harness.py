"""Run a worker against a real control plane app over HTTP, in one test process (no subprocess, no Docker).

The control plane is `create_app` behind a `TestClient` (dispatcher off); the worker gets an `HttpControlPlaneClient`
whose HTTP transport is that client. This replaces the old in-process runs: both sides talk only through the contract.
"""

import functools
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.client import ControlPlaneClient
from sdlc_contract.states import RunStatus
from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.core.queue import claim_run
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.common import fail_if_not_terminal
from sdlc_worker.http_client import HttpControlPlaneClient
from sdlc_worker.pipeline import run_worker
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.workspaces import local_workspace_factory

WorkerFn = Callable[[int, ControlPlaneClient], RunStatus]


def control_plane(factory: sessionmaker[Session], work_dir: Path, **settings: Any) -> TestClient:
    """The control plane app (dispatcher off) behind a TestClient; artifacts go to `work_dir/artifacts`."""
    values: dict[str, Any] = {"dispatcher_enabled": False, "work_dir": work_dir, "web_dir": None, **settings}
    return TestClient(create_app(Settings(_env_file=None, **values), factory))


def http_client(factory: sessionmaker[Session], run_id: int, api: TestClient, token_dir: Path) -> ControlPlaneClient:
    """A worker client for `run_id` with a fresh run token, talking to `api`."""
    with session_scope(factory) as s:
        token = RunService(s).issue_worker_token(run_id)
    token_dir.mkdir(parents=True, exist_ok=True)
    token_file = token_dir / f"token-{run_id}"
    token_file.write_text(token + "\n")
    return HttpControlPlaneClient("http://testserver", run_id, token_file, http=api)  # type: ignore[arg-type]


def run_over_http(
    run_id: int,
    factory: sessionmaker[Session],
    tmp: Path,
    worker_fn: WorkerFn,
    *,
    api: TestClient | None = None,
    **settings: Any,
) -> RunStatus:
    """Claim the QUEUED run, run `worker_fn` with an HTTP client against the app, return the run's final status.
    A worker crash fails the run, as a launcher would."""
    with session_scope(factory) as s:
        claim_run(s, run_id)
    api = api or control_plane(factory, tmp / "work", **settings)
    client = http_client(factory, run_id, api, tmp / "tokens")
    try:
        worker_fn(run_id, client)
    except Exception as exc:
        fail_if_not_terminal(factory, run_id, f"{type(exc).__name__}: {exc}")
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    with session_scope(factory) as s:
        return RunStatus(RunService(s).get_run(run_id).status)


def dummy_worker(tmp: Path) -> WorkerFn:
    """Git workspaces and dummy stages, no gates (the M2 pipeline)."""
    settings = WorkerSettings(work_dir=tmp / "work")
    workspaces = local_workspace_factory(
        settings.work_dir, author_name=settings.git_author_name, author_email=settings.git_author_email
    )
    return functools.partial(run_worker, workspace_factory=workspaces)


class ThreadLauncher:
    """A test-only launcher: runs `worker_fn` in threads with an HTTP client against the app (`bind` it first).
    Real launchers start a process or a container; this one keeps the dispatcher tests fast."""

    def __init__(self, factory: sessionmaker[Session], worker_fn: WorkerFn, token_dir: Path, *, max_parallel: int = 2):
        self._factory = factory
        self._worker_fn = worker_fn
        self._token_dir = token_dir
        self._api: TestClient | None = None
        self._pool = ThreadPoolExecutor(max_parallel, thread_name_prefix="test-worker")
        self._lock = threading.Lock()
        self._in_flight = 0
        self._max = max_parallel

    def bind(self, api: TestClient) -> None:
        self._api = api

    def has_capacity(self) -> bool:
        with self._lock:
            return self._in_flight < self._max

    def launch(self, run_id: int) -> None:
        assert self._api is not None, "bind the launcher to the app first"
        client = http_client(self._factory, run_id, self._api, self._token_dir)
        with self._lock:
            self._in_flight += 1
        self._pool.submit(self._run, run_id, client)

    def _run(self, run_id: int, client: ControlPlaneClient) -> None:
        try:
            self._worker_fn(run_id, client)
        except Exception as exc:
            fail_if_not_terminal(self._factory, run_id, f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._in_flight -= 1

    def shutdown(self, wait: bool) -> None:
        self._pool.shutdown(wait=wait, cancel_futures=not wait)


def app_with_threads(
    settings: Settings, factory: sessionmaker[Session], worker_fn: WorkerFn
) -> tuple[TestClient, ThreadLauncher]:
    """The app with the dispatcher on and a ThreadLauncher; enter the returned client with `with`."""
    launcher = ThreadLauncher(factory, worker_fn, settings.work_dir / "tokens")
    app = create_app(settings, factory, launcher=launcher)
    launcher.bind(TestClient(app))
    return TestClient(app), launcher
