"""LocalLauncher (dev): one `sdlc-worker` subprocess per run, talking to the control plane over HTTP.

The worker gets its run token as a file (never an environment value) and the non-secret settings the Docker launcher
passes, plus the host paths of the secret files. No control-plane secret (database URL, Git API token) reaches it.
"""

import contextlib
import logging
import os
import shlex
import shutil
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.common import fail_if_not_terminal
from sdlc_control_plane.launcher.docker import PASSED_SETTINGS, WORKER_SECRETS, write_private

logger = logging.getLogger(__name__)
Popen = Callable[..., "subprocess.Popen[bytes]"]
STOP_GRACE_S = 10.0
LOG_TAIL_CHARS = 2000


def worker_env(settings: Settings, base: dict[str, str] | None = None) -> dict[str, str]:
    """The worker's environment: `base` (default: this process's) without any SDLC_* variable, then the non-secret
    settings and the secret files' paths."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if not k.startswith("SDLC_")}
    for name in (*PASSED_SETTINGS, "java_home"):
        value = getattr(settings, name)
        if value is not None:
            env[f"SDLC_{name.upper()}"] = str(value)
    for attr, variable in WORKER_SECRETS.values():
        path: Path | None = getattr(settings, attr)
        if path is not None:
            env[variable] = str(path.expanduser().resolve())
    env["SDLC_WORK_DIR"] = str(settings.work_dir)
    env["SDLC_CONTROL_PLANE_URL"] = settings.control_plane_url
    return env


def _tail(path: Path) -> str:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return ""
    return text[-LOG_TAIL_CHARS:].strip()


class LocalLauncher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        *,
        max_parallel: int,
        popen: Popen = subprocess.Popen,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._max_parallel = max_parallel
        self._popen = popen
        self._lock = threading.Lock()
        self._running: dict[int, subprocess.Popen[bytes]] = {}
        self._waiters: list[threading.Thread] = []
        self._stopping = False  # set by shutdown(): workers it stops are not failures

    def has_capacity(self) -> bool:
        with self._lock:
            return len(self._running) < self._max_parallel

    def launch(self, run_id: int) -> None:
        work = self._settings.work_dir
        with session_scope(self._factory) as s:
            token = RunService(s).issue_worker_token(run_id)
        secrets_dir = work / "secrets" / str(run_id)
        token_file = secrets_dir / "run_token"
        write_private(token_file, token)
        log_path = work / "logs" / f"run-{run_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        log: IO[Any] = os.fdopen(fd, "wb")
        argv = [
            *shlex.split(self._settings.local_worker_cmd),
            "--run-id",
            str(run_id),
            "--control-plane",
            self._settings.control_plane_url,
            "--token-file",
            str(token_file),
        ]
        try:
            proc = self._popen(
                argv,
                env=worker_env(self._settings),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # a terminal's Ctrl-C reaches the control plane, which stops its workers
            )
        except OSError as exc:
            log.close()
            shutil.rmtree(secrets_dir, ignore_errors=True)
            fail_if_not_terminal(self._factory, run_id, f"worker could not start: {argv[0]}: {exc.strerror or exc}")
            return
        log.close()
        with self._lock:
            self._running[run_id] = proc
        waiter = threading.Thread(
            target=self._wait, args=(run_id, proc, secrets_dir, log_path), name=f"local-worker-{run_id}", daemon=True
        )
        self._waiters.append(waiter)
        waiter.start()

    def _wait(self, run_id: int, proc: "subprocess.Popen[bytes]", secrets_dir: Path, log_path: Path) -> None:
        code = proc.wait()
        shutil.rmtree(secrets_dir, ignore_errors=True)
        with self._lock:
            self._running.pop(run_id, None)
            stopping = self._stopping
        if code != 0 and not stopping:
            logger.error("local worker for run %s exited with code %s", run_id, code)
            fail_if_not_terminal(self._factory, run_id, f"worker exited {code}: {_tail(log_path)}")

    def shutdown(self, wait: bool) -> None:
        """Stop every local worker (SIGTERM, then SIGKILL after a grace period). Their runs stay as they are; the next
        startup marks the active ones INTERRUPTED."""
        with self._lock:
            self._stopping = True
            procs = list(self._running.values())
        for proc in procs:
            _signal(proc, signal.SIGTERM)
        for proc in procs:
            try:
                proc.wait(timeout=STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                _signal(proc, signal.SIGKILL)
                proc.wait()
        if wait:
            for waiter in self._waiters:
                waiter.join(timeout=STOP_GRACE_S)


def _signal(proc: "subprocess.Popen[bytes]", sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)
