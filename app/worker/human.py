"""wait_for_human(): the one way the worker waits for a person (CLAUDE.md rule 5, architecture §11).

V1 is pause-and-wait: the worker asks the control plane, then long-polls for the reply and heartbeats meanwhile.
"""

from dataclasses import dataclass

from app.core.human import ENDING, HumanDecision, HumanRequest, InlineComment, RequestStatus
from app.core.states import RunStatus
from app.worker.client import ControlPlaneClient


class RunEnded(Exception):
    """The human (or the expiry sweep) ended the run while the worker waited; the control plane already set
    `status`, so the worker returns it without calling finish_run."""

    def __init__(self, status: RunStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status


@dataclass(frozen=True)
class HumanLoop:
    poll_s: float = 30.0


def wait_for_human(client: ControlPlaneClient, run_id: int, request: HumanRequest, *, poll_s: float) -> HumanDecision:
    request_id = client.request_human(run_id, request)
    client.log(run_id, request.stage, "info", f"waiting for a human: {request.kind.value} (request {request_id})")
    while True:
        client.heartbeat(run_id)
        reply = client.human_reply(run_id, request_id, wait_s=poll_s)
        if reply.status is RequestStatus.PENDING:
            continue
        if reply.status is RequestStatus.EXPIRED:
            raise RunEnded(RunStatus.PARKED, f"request {request_id} expired")
        if reply.status is RequestStatus.CANCELLED or reply.decision is None:
            raise RunEnded(RunStatus.CANCELLED, f"request {request_id} cancelled")
        decision = reply.decision
        if decision.decision in ENDING:
            raise RunEnded(RunStatus.CANCELLED, f"{decision.decision.value} by {decision.actor}")
        if decision.decision not in request.options:  # the control plane checks too (decision 1)
            raise ValueError(f"{decision.decision.value} was not offered for request {request_id}")
        client.log(run_id, request.stage, "info", f"{decision.decision.value} by {decision.actor}")
        return decision


def _inline(comment: InlineComment) -> str:
    if comment.criterion:
        return f"- {comment.criterion}: {comment.text}"
    if comment.file and comment.line:
        return f"- {comment.file}:{comment.line}: {comment.text}"
    if comment.file:
        return f"- {comment.file}: {comment.text}"
    return f"- {comment.text}"


def render_human_feedback(title: str, decision: HumanDecision) -> str:
    """A human's comments as a Markdown feedback section for the agent at the re-entry stage."""
    parts = [f"## {title}"]
    if decision.comment.strip():
        parts.append(decision.comment.strip())
    if decision.inline_comments:
        parts.append("### Inline comments")
        parts.append("\n".join(_inline(c) for c in decision.inline_comments))
    return "\n\n".join(parts) + "\n"


def answer_section(question: str, answer: str) -> str:
    return f"## Answer from a human\n\n**Question:** {question}\n\n**Answer:** {answer}\n"
