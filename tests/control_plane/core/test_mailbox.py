import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.mailbox import MessageStatus, MessageType
from sdlc_control_plane.core.approvals import NotPending
from sdlc_control_plane.core.mailbox_service import MailboxService
from sdlc_control_plane.core.runs import NotFound, RunService
from sdlc_control_plane.db.models import AuditEvent
from sdlc_control_plane.db.session import session_scope


def _run(s: Session, url: str = "file:///r.git") -> int:
    service = RunService(s)
    repo = service.create_repository(
        name="r", url=url, stack="java", build_tool="gradle", autonomy_level="autonomous", config={}, actor="me"
    )
    return service.create_run(repository_id=repo.id, base_branch="main", request_text="x", actor="me").id


def _work_item(s: Session, run_id: int) -> int:
    return RunService(s).get_run(run_id).job.work_item_id


def test_post_and_deliver(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        wi = _work_item(s, rid)
        box = MailboxService(s)
        first = box.post(wi, MessageType.INFO, "use UTC", actor="me")
        box.post(wi, MessageType.PAUSE, "", actor="me")
        second = box.post(wi, MessageType.INFO, "keep it short", actor="me")
        assert first.status == MessageStatus.PENDING
        delivered = box.deliver(rid, frozenset({MessageType.INFO}))
        assert [m.id for m in delivered] == [first.id, second.id]
        assert all(m.status == MessageStatus.DELIVERED and m.run_id == rid for m in delivered)
        assert all(m.delivered_at is not None for m in delivered)
        statuses = [(m.type, m.status) for m in box.list(wi)]
        assert statuses == [("info", "delivered"), ("pause", "pending"), ("info", "delivered")]
        actions = [a.action for a in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert actions.count("message.posted") == 3
        assert actions.count("message.delivered") == 2


def test_deliver_is_once(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        box = MailboxService(s)
        box.post(_work_item(s, rid), MessageType.INFO, "a", actor="me")
        assert len(box.deliver(rid, frozenset(MessageType))) == 1
        assert box.deliver(rid, frozenset(MessageType)) == []


def test_deliver_only_own_work_item(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        other = _run(s, "file:///other.git")
        box = MailboxService(s)
        box.post(_work_item(s, other), MessageType.INFO, "a", actor="me")
        assert box.deliver(rid, frozenset(MessageType)) == []


def test_settle_only_own_delivered(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        other = _run(s, "file:///other.git")
        box = MailboxService(s)
        msg = box.post(_work_item(s, rid), MessageType.INFO, "a", actor="me")
        with pytest.raises(NotPending):
            box.settle(rid, msg.id, applied=True, note="too early")  # pending, not delivered
        box.deliver(rid, frozenset(MessageType))
        with pytest.raises(NotFound):
            box.settle(other, msg.id, applied=True, note="x")
        with pytest.raises(NotFound):
            box.settle(rid, 9999, applied=True, note="x")
        settled = box.settle(rid, msg.id, applied=True, note="shown to the tests agent")
        assert (settled.status, settled.note) == (MessageStatus.APPLIED, "shown to the tests agent")
        assert settled.settled_at is not None
        with pytest.raises(NotPending):
            box.settle(rid, msg.id, applied=False, note="again")
        actions = [a.action for a in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert "message.applied" in actions


def test_settle_rejected(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        box = MailboxService(s)
        msg = box.post(_work_item(s, rid), MessageType.RESUME, "", actor="me")
        box.deliver(rid, frozenset(MessageType))
        assert box.settle(rid, msg.id, applied=False, note="the run is not paused").status == MessageStatus.REJECTED
        actions = [a.action for a in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert "message.rejected" in actions


def test_post_unknown_work_item(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s, pytest.raises(NotFound):
        MailboxService(s).post(999, MessageType.INFO, "a", actor="me")


def test_post_body_cap(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        with pytest.raises(ValueError):
            MailboxService(s).post(_work_item(s, rid), MessageType.INFO, "x" * 20_001, actor="me")


def test_to_mail_message(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        rid = _run(s)
        box = MailboxService(s)
        box.post(_work_item(s, rid), MessageType.INSTRUCTION, "rename it", actor="ann")
        (row,) = box.deliver(rid, frozenset(MessageType))
        mail = MailboxService.to_mail(row)
        assert (mail.id, mail.type, mail.body, mail.sender) == (row.id, MessageType.INSTRUCTION, "rename it", "ann")


def test_run_end_rejects_messages_it_holds(session_factory: sessionmaker[Session]) -> None:
    from sdlc_contract.states import RunStatus

    with session_scope(session_factory) as s:
        rid = _run(s)
        service, box = RunService(s), MailboxService(s)
        service.transition(rid, RunStatus.RUNNING, actor="system")
        wi = _work_item(s, rid)
        held = box.post(wi, MessageType.INFO, "a", actor="me")
        box.deliver(rid, frozenset(MessageType))
        later = box.post(wi, MessageType.INFO, "for the next job", actor="me")
        service.transition(rid, RunStatus.INTERRUPTED, actor="system", error="heartbeat lost")
        s.flush()
        assert (held.status, held.note) == ("rejected", "the run ended (INTERRUPTED) before applying it")
        assert held.settled_at is not None
        assert later.status == "pending"  # info waits for the next run of the work item
        actions = [a.action for a in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert "message.rejected" in actions


def test_run_end_rejects_pending_control_messages(session_factory: sessionmaker[Session]) -> None:
    from sdlc_contract.states import RunStatus

    with session_scope(session_factory) as s:
        rid = _run(s)
        service, box = RunService(s), MailboxService(s)
        service.transition(rid, RunStatus.RUNNING, actor="system")
        wi = _work_item(s, rid)
        cancel = box.post(wi, MessageType.CANCEL, "", actor="me")
        pause = box.post(wi, MessageType.PAUSE, "", actor="me")
        service.transition(rid, RunStatus.DONE, actor="worker")
        s.flush()
        assert [(m.status, m.note) for m in (cancel, pause)] == [("rejected", "no run was active to apply it")] * 2


def test_control_message_needs_an_active_or_queued_run(session_factory: sessionmaker[Session]) -> None:
    from sdlc_contract.states import RunStatus
    from sdlc_control_plane.core.mailbox_service import NoActiveRun

    with session_scope(session_factory) as s:
        rid = _run(s)
        wi = _work_item(s, rid)
        box = MailboxService(s)
        assert box.post(wi, MessageType.PAUSE, "", actor="me").status == "pending"  # queued run
        service = RunService(s)
        service.transition(rid, RunStatus.RUNNING, actor="system")
        service.transition(rid, RunStatus.DONE, actor="worker")
        for kind in (MessageType.PAUSE, MessageType.RESUME, MessageType.CANCEL):
            with pytest.raises(NoActiveRun):
                box.post(wi, kind, "", actor="me")
        assert box.post(wi, MessageType.INFO, "for the next job", actor="me").status == "pending"
