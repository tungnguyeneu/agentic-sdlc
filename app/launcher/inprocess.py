"""InProcessLauncher (dev): runs workers in threads of the control plane process."""

import functools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core.queue import claim_run
from app.core.runs import RunService
from app.core.settings import Settings
from app.db.session import session_scope
from app.launcher.inprocess_client import InProcessControlPlaneClient
from app.scm.base import ScmClient
from app.scm.gitea import GiteaClient
from sdlc_contract.client import ControlPlaneClient
from sdlc_contract.secrets import read_secret_file
from sdlc_contract.states import TERMINAL, RunStatus
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.wiring import WorkerFn, build_worker, publisher


def worker_settings(settings: Settings) -> WorkerSettings:
    """The worker's settings taken from the control plane's (in-process runs only)."""
    return WorkerSettings(**{name: getattr(settings, name) for name in WorkerSettings.model_fields})


def default_worker_fn(settings: Settings) -> WorkerFn:
    """The real worker for in-process runs (the wiring lives in sdlc_worker/wiring.py)."""
    return build_worker(worker_settings(settings))


__all__ = ["WorkerFn", "build_worker", "default_worker_fn", "publisher"]
ClientFactory = Callable[[], ControlPlaneClient]
logger = logging.getLogger(__name__)


def make_scm(settings: Settings) -> ScmClient | None:
    """The control plane's Git host client (opens PRs), or None while no API token file is set."""
    if settings.git_api_token_file is None:
        return None
    return GiteaClient(settings.git_base_url, read_secret_file(settings.git_api_token_file, "Git API token file"))


def client_factory(
    settings: Settings,
    session_factory: sessionmaker[Session],
    artifact_dir: Path,
    *,
    stop: threading.Event | None = None,
) -> ClientFactory:
    """In-process clients with the approval expiry and the Git host (PR creation) from the settings. Setting `stop`
    ends every worker that waits for a human (control plane shutdown)."""

    def make() -> ControlPlaneClient:
        return InProcessControlPlaneClient(
            session_factory,
            artifact_dir=artifact_dir,
            approval_expiry=timedelta(hours=settings.approval_expiry_h),
            scm=functools.partial(make_scm, settings),
            git_base_url=settings.git_base_url,
            stop=stop,
        )

    return make


def fail_if_not_terminal(session_factory: sessionmaker[Session], run_id: int, error: str) -> None:
    """Mark a run FAILED after a crash, unless it already ended. Never raises."""
    try:
        with session_scope(session_factory) as s:
            service = RunService(s)
            if RunStatus(service.get_run(run_id).status) not in TERMINAL:
                service.transition(run_id, RunStatus.FAILED, actor="system", error=error)
    except Exception:
        logger.exception("could not mark run %s as failed", run_id)


class InProcessLauncher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        max_parallel: int,
        worker_fn: WorkerFn,
        artifact_dir: Path,
        make_client: ClientFactory | None = None,
    ) -> None:
        self._factory = session_factory
        self._artifact_dir = artifact_dir
        self._make_client = make_client
        self._max_parallel = max_parallel
        self._worker_fn = worker_fn
        self._executor = ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix="worker")
        self._lock = threading.Lock()
        self._in_flight = 0

    def has_capacity(self) -> bool:
        with self._lock:
            return self._in_flight < self._max_parallel

    def launch(self, run_id: int) -> None:
        with self._lock:
            self._in_flight += 1
        try:
            future = self._executor.submit(self._worker_fn, run_id, self._client())
        except BaseException:
            with self._lock:
                self._in_flight -= 1
            raise
        future.add_done_callback(lambda f: self._done(run_id, f))

    def _client(self) -> ControlPlaneClient:
        if self._make_client is not None:
            return self._make_client()
        return InProcessControlPlaneClient(self._factory, artifact_dir=self._artifact_dir)

    def shutdown(self, wait: bool) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=not wait)

    def _done(self, run_id: int, future: "Future[RunStatus]") -> None:
        with self._lock:
            self._in_flight -= 1
        if future.cancelled():
            return
        exc = future.exception()
        if exc is None:
            return
        logger.error("worker for run %s crashed", run_id, exc_info=exc)
        fail_if_not_terminal(self._factory, run_id, f"{type(exc).__name__}: {exc}")


def run_inline(
    run_id: int,
    session_factory: sessionmaker[Session],
    worker_fn: WorkerFn,
    *,
    artifact_dir: Path,
    make_client: ClientFactory | None = None,
) -> RunStatus:
    """Claim one QUEUED run and execute it in the current thread (worker CLI)."""
    with session_scope(session_factory) as s:
        claim_run(s, run_id)
    client = make_client() if make_client is not None else None
    try:
        worker_fn(run_id, client or InProcessControlPlaneClient(session_factory, artifact_dir=artifact_dir))
    except Exception as exc:
        logger.exception("worker for run %s crashed", run_id)
        fail_if_not_terminal(session_factory, run_id, f"{type(exc).__name__}: {exc}")
    with session_scope(session_factory) as s:
        return RunStatus(RunService(s).get_run(run_id).status)
