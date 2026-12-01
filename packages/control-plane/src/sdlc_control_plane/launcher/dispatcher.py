"""Dispatcher: claims queued runs and hands them to the RunLauncher (control plane, background thread)."""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.clock import utcnow
from sdlc_control_plane.core.approvals import ApprovalService
from sdlc_control_plane.core.queue import claim_next_run, recover_on_startup, recover_stale
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.base import RunLauncher
from sdlc_control_plane.launcher.common import fail_if_not_terminal

logger = logging.getLogger(__name__)


class Dispatcher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        launcher: RunLauncher,
        *,
        interval_s: float,
        heartbeat_timeout_s: int,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._factory = session_factory
        self._launcher = launcher
        self._interval_s = interval_s
        self._stale_after = timedelta(seconds=heartbeat_timeout_s)
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> int | None:
        """Park runs whose human request expired, interrupt stale runs, then claim and launch one run if the launcher
        has capacity."""
        with session_scope(self._factory) as s:
            expired = ApprovalService(s, clock=self._clock).expire_due(self._clock())
        if expired:
            logger.warning("approval requests expired, runs parked: %s", expired)
        with session_scope(self._factory) as s:
            stale = recover_stale(s, now=self._clock(), stale_after=self._stale_after)
        if stale:
            logger.warning("runs interrupted (heartbeat lost): %s", stale)
        if not self._launcher.has_capacity():
            return None
        with session_scope(self._factory) as s:
            run = claim_next_run(s, clock=self._clock)
            run_id = None if run is None else run.id
        if run_id is None:
            return None
        try:
            self._launcher.launch(run_id)
        except Exception as exc:
            logger.exception("launch failed for run %s", run_id)
            fail_if_not_terminal(self._factory, run_id, f"launch failed: {type(exc).__name__}: {exc}")
        return run_id

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="dispatcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self) -> None:
        recovered = False
        while not self._stop.is_set():
            try:
                if not recovered:
                    with session_scope(self._factory) as s:
                        ids = recover_on_startup(s)
                    if ids:
                        logger.warning("runs interrupted by restart: %s", ids)
                    recovered = True
                while not self._stop.is_set() and self.tick() is not None:
                    pass
            except Exception:
                logger.exception("dispatcher iteration failed; retrying")
            self._stop.wait(self._interval_s)
