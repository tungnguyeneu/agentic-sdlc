"""Work item mailbox types (architecture §7): pure, shared by the control plane and the worker.

The service that stores messages is sdlc_control_plane/core/mailbox_service.py (control plane only).
"""

from dataclasses import dataclass
from enum import StrEnum

MAX_BODY_CHARS = 20_000


class MessageType(StrEnum):
    INFO = "info"
    INSTRUCTION = "instruction"
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"


# Types whose body carries the message; for the others the body may be empty.
BODY_REQUIRED = frozenset({MessageType.INFO, MessageType.INSTRUCTION})


class MessageStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    APPLIED = "applied"
    REJECTED = "rejected"


@dataclass(frozen=True)
class MailMessage:
    """A message delivered to a run's worker."""

    id: int
    type: MessageType
    body: str
    sender: str
