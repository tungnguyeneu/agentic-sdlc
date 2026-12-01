"""Human requests and decisions (architecture §6, §11): shared by the control plane and the worker.

Pure definitions: no database access. The control plane stores requests in `approval_request`
(`sdlc_control_plane/core/approvals.py`); the worker reaches them only through `ControlPlaneClient`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sdlc_contract.states import PIPELINE, RunStatus, Stage


class RequestKind(StrEnum):
    PLAN = "plan"
    TESTS = "tests"
    PRE_PR = "pre_pr"
    QUESTION = "question"
    ESCALATION = "escalation"
    MANUAL_FIX = "manual_fix"


class Decision(StrEnum):
    APPROVE = "approve"
    EDIT = "edit"
    REQUEST_CHANGES = "request_changes"
    REJECT = "reject"
    ABORT = "abort"
    ANSWER = "answer"
    RETRY = "retry"
    FIX_BY_HAND = "fix_by_hand"
    RESUME = "resume"


class RequestStatus(StrEnum):
    PENDING = "pending"
    DECIDED = "decided"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


# The run's state while a request of this kind waits.
WAIT_STATUS: Mapping[RequestKind, RunStatus] = {
    RequestKind.PLAN: RunStatus.AWAITING_APPROVAL,
    RequestKind.TESTS: RunStatus.AWAITING_APPROVAL,
    RequestKind.PRE_PR: RunStatus.AWAITING_APPROVAL,
    RequestKind.QUESTION: RunStatus.AWAITING_INPUT,
    RequestKind.ESCALATION: RunStatus.ESCALATED,
    RequestKind.MANUAL_FIX: RunStatus.ESCALATED,
}

# Decisions that end the run (the control plane moves it to CANCELLED when it records them).
ENDING: frozenset[Decision] = frozenset({Decision.REJECT, Decision.ABORT})

# Stages a change request may send the run back to (architecture §6).
CHANGE_STAGES: tuple[Stage, ...] = (Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT)

_APPROVAL_KINDS: Mapping[str, frozenset[RequestKind]] = {
    "supervised": frozenset({RequestKind.PLAN, RequestKind.TESTS, RequestKind.PRE_PR}),
    "standard": frozenset({RequestKind.PLAN, RequestKind.PRE_PR}),
    "autonomous": frozenset(),
}


@dataclass(frozen=True)
class InlineComment:
    text: str
    file: str | None = None
    line: int | None = None
    criterion: str | None = None  # an acceptance criterion id, e.g. "AC-1"


@dataclass(frozen=True)
class HumanRequest:
    kind: RequestKind
    stage: Stage
    summary: str
    options: tuple[Decision, ...]
    artifacts: tuple[tuple[str, int], ...] = ()  # (name, version): what the human is asked to look at
    checkpoint_sha: str | None = None
    suggested_reentry: Stage | None = None
    question: str | None = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class HumanDecision:
    decision: Decision
    comment: str = ""
    reentry_stage: Stage | None = None
    inline_comments: tuple[InlineComment, ...] = ()
    plan: Mapping[str, Any] | None = None  # `edit` only: the full edited plan
    answer: str | None = None  # `answer` only
    actor: str = ""


@dataclass(frozen=True)
class HumanReply:
    status: RequestStatus
    decision: HumanDecision | None = None


def allowed_reentry(kind: RequestKind, decision: Decision, stage: Stage) -> tuple[Stage, ...]:
    """Stages a decision may send the run back to; `()` when the decision takes no re-entry stage."""
    upto = PIPELINE[: PIPELINE.index(stage) + 1]
    if decision is Decision.REQUEST_CHANGES:
        return tuple(s for s in CHANGE_STAGES if s in upto)
    if decision in (Decision.RETRY, Decision.RESUME):
        return tuple(s for s in upto if s is not Stage.PR)
    return ()


def required_approvals(autonomy: str, approve_tests: bool, *, approve_plan: bool = True) -> frozenset[RequestKind]:
    """The approvals a run asks for (architecture §6). Unknown levels are treated as `supervised`.
    `approve_tests` adds the tests approval; `approve_plan=False` removes the plan approval."""
    kinds = _APPROVAL_KINDS.get(autonomy, _APPROVAL_KINDS["supervised"])
    if approve_tests:
        kinds = kinds | {RequestKind.TESTS}
    if not approve_plan:
        kinds = kinds - {RequestKind.PLAN}
    return kinds
