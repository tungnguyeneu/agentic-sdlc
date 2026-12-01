"""MailboxService: work item messages on the control plane (architecture §7, §8).

A human posts a message to a work item; the run that reads it (`deliver`) owns it and settles it as applied or
rejected with a note. A message posted while no run is active waits for the next run of the work item.
Services flush and never commit.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sdlc_contract.clock import utcnow
from sdlc_contract.mailbox import MAX_BODY_CHARS, MailMessage, MessageStatus, MessageType
from sdlc_contract.states import ACTIVE, RunStatus
from sdlc_control_plane.core.approvals import NotPending
from sdlc_control_plane.core.runs import CONTROL_MESSAGES, NotFound, RunService
from sdlc_control_plane.db.models import AuditEvent, Job, Message, Run, WorkItem


class NoActiveRun(Exception):
    """pause, resume and cancel act on an active or queued run; the work item has none."""


class MailboxService:
    def __init__(self, session: Session, clock: Callable[[], datetime] = utcnow) -> None:
        self.session = session
        self.clock = clock

    def post(self, work_item_id: int, type: MessageType, body: str, *, actor: str) -> Message:
        if self.session.get(WorkItem, work_item_id) is None:
            raise NotFound(f"work item {work_item_id}")
        if len(body) > MAX_BODY_CHARS:
            raise ValueError(f"message body over {MAX_BODY_CHARS} characters")
        if MessageType(type).value in CONTROL_MESSAGES:
            live = [s.value for s in (*ACTIVE, RunStatus.QUEUED)]
            busy = self.session.scalar(
                select(Run.id)
                .join(Job, Run.job_id == Job.id)
                .where(Job.work_item_id == work_item_id, Run.status.in_(live))
                .limit(1)
            )
            if busy is None:
                raise NoActiveRun(f"no run of work item {work_item_id} is active or queued: nothing to {type}")
        message = Message(
            work_item_id=work_item_id,
            type=MessageType(type),
            body=body,
            sender=actor,
            status=MessageStatus.PENDING,
            created_at=self.clock(),
        )
        self.session.add(message)
        self.session.flush()
        self._audit(actor, "message.posted", message, {"type": message.type})
        return message

    def deliver(self, run_id: int, types: frozenset[MessageType]) -> list[Message]:
        """The pending messages of the run's work item with a type in `types`, oldest first, now delivered to it."""
        run = RunService(self.session).get_run(run_id)
        rows = list(
            self.session.scalars(
                select(Message)
                .where(
                    Message.work_item_id == run.job.work_item_id,
                    Message.status == MessageStatus.PENDING,
                    Message.type.in_([str(t) for t in types]),
                )
                .order_by(Message.id)
                .with_for_update()
            )
        )
        now = self.clock()
        for message in rows:
            message.run_id = run_id
            message.status = MessageStatus.DELIVERED
            message.delivered_at = now
            self._audit("worker", "message.delivered", message, {"run_id": run_id})
        self.session.flush()
        return rows

    def settle(self, run_id: int, message_id: int, *, applied: bool, note: str) -> Message:
        message = self.session.scalar(select(Message).where(Message.id == message_id).with_for_update())
        if message is None or (message.run_id is not None and message.run_id != run_id):
            raise NotFound(f"message {message_id} of run {run_id}")
        if message.status != MessageStatus.DELIVERED:
            raise NotPending(f"message {message_id} is {message.status}")
        message.status = MessageStatus.APPLIED if applied else MessageStatus.REJECTED
        message.note = note[:MAX_BODY_CHARS]
        message.settled_at = self.clock()
        self._audit("worker", f"message.{message.status}", message, {"run_id": run_id, "note": message.note})
        self.session.flush()
        return message

    def list(self, work_item_id: int) -> list[Message]:
        return list(
            self.session.scalars(select(Message).where(Message.work_item_id == work_item_id).order_by(Message.id))
        )

    @staticmethod
    def to_mail(message: Message) -> MailMessage:
        return MailMessage(id=message.id, type=MessageType(message.type), body=message.body, sender=message.sender)

    def _audit(self, actor: str, action: str, message: Message, payload: dict[str, Any]) -> None:
        self.session.add(
            AuditEvent(
                actor=actor,
                action=action,
                target=f"message:{message.id}",
                payload={"work_item_id": message.work_item_id, **payload},
                ts=self.clock(),
            )
        )
