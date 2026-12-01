import time

from sqlalchemy.orm import Session, sessionmaker

from app.launcher.dispatcher import Dispatcher
from sdlc_contract.states import RunStatus
from tests.launcher.helpers import claimed_run, load, queue_run


class FakeLauncher:
    def __init__(self, capacity: bool = True, fail: bool = False) -> None:
        self.capacity = capacity
        self.fail = fail
        self.launched: list[int] = []

    def has_capacity(self) -> bool:
        return self.capacity

    def launch(self, run_id: int) -> None:
        if self.fail:
            raise OSError("no threads")
        self.launched.append(run_id)

    def shutdown(self, wait: bool) -> None:
        pass


def _dispatcher(factory: sessionmaker[Session], launcher: FakeLauncher) -> Dispatcher:
    return Dispatcher(factory, launcher, interval_s=0.01, heartbeat_timeout_s=300)


def test_tick_claims_and_launches(session_factory: sessionmaker[Session]) -> None:
    rid = queue_run(session_factory)
    launcher = FakeLauncher()
    assert _dispatcher(session_factory, launcher).tick() == rid
    assert launcher.launched == [rid]
    assert load(session_factory, rid).status == RunStatus.RUNNING


def test_tick_respects_capacity(session_factory: sessionmaker[Session]) -> None:
    rid = queue_run(session_factory)
    assert _dispatcher(session_factory, FakeLauncher(capacity=False)).tick() is None
    assert load(session_factory, rid).status == RunStatus.QUEUED


def test_tick_marks_run_failed_when_launch_raises(session_factory: sessionmaker[Session]) -> None:
    rid = queue_run(session_factory)
    _dispatcher(session_factory, FakeLauncher(fail=True)).tick()
    run = load(session_factory, rid)
    assert run.status == RunStatus.FAILED
    assert run.error == "launch failed: OSError: no threads"


def test_start_recovers_then_dispatches(session_factory: sessionmaker[Session]) -> None:
    orphan = claimed_run(session_factory, url="file:///a.git")
    queued = queue_run(session_factory, url="file:///b.git")
    launcher = FakeLauncher()
    dispatcher = _dispatcher(session_factory, launcher)
    dispatcher.start()
    try:
        deadline = time.monotonic() + 5
        while not launcher.launched and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        dispatcher.stop()
    assert launcher.launched == [queued]
    assert load(session_factory, orphan).status == RunStatus.INTERRUPTED


def test_dispatcher_tick_expires(session_factory: sessionmaker[Session]) -> None:
    from datetime import timedelta

    from app.core.approvals import ApprovalService
    from app.db.session import session_scope
    from sdlc_contract.clock import utcnow
    from sdlc_contract.human import Decision, HumanRequest, RequestKind
    from sdlc_contract.states import Stage

    rid = claimed_run(session_factory)
    with session_scope(session_factory) as s:
        request = HumanRequest(RequestKind.PLAN, Stage.PLAN, "plan", (Decision.APPROVE,))
        ApprovalService(s).create(rid, request, expires_in=timedelta(hours=1))
    later = utcnow() + timedelta(hours=2)
    dispatcher = Dispatcher(
        session_factory, FakeLauncher(capacity=False), interval_s=0.01, heartbeat_timeout_s=10**9, clock=lambda: later
    )
    dispatcher.tick()
    assert load(session_factory, rid).status == RunStatus.PARKED
