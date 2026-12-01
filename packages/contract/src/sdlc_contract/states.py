"""Run states, pipeline stages and the run state machine (architecture §10).

Pure definitions: no database access. Every status change is checked with check_transition().
"""

from collections.abc import Mapping
from enum import StrEnum


class RunStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    AWAITING_INPUT = "AWAITING_INPUT"
    ESCALATED = "ESCALATED"
    PAUSED = "PAUSED"
    PARKED = "PARKED"
    PR_OPEN = "PR_OPEN"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"


class Stage(StrEnum):
    PLAN = "plan"
    TESTS = "tests"
    IMPLEMENT = "implement"
    BUILD = "build"
    STYLE = "style"
    COVERAGE = "coverage"
    REVIEW = "review"
    SONAR = "sonar"
    PR = "pr"


class StageStatus(StrEnum):
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"


class JobKind(StrEnum):
    INITIAL = "initial"
    FOLLOW_UP = "follow_up"
    CHANGE_REQUEST = "change_request"


PIPELINE: tuple[Stage, ...] = tuple(Stage)

# A live worker owns the run branch in these states.
ACTIVE: frozenset[RunStatus] = frozenset(
    {
        RunStatus.RUNNING,
        RunStatus.AWAITING_APPROVAL,
        RunStatus.AWAITING_INPUT,
        RunStatus.ESCALATED,
        RunStatus.PAUSED,
    }
)
TERMINAL: frozenset[RunStatus] = frozenset(
    {RunStatus.DONE, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.INTERRUPTED}
)

_S = RunStatus
TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]] = {
    _S.QUEUED: frozenset({_S.RUNNING, _S.CANCELLED}),
    _S.RUNNING: frozenset(
        {
            _S.AWAITING_APPROVAL,
            _S.AWAITING_INPUT,
            _S.ESCALATED,
            _S.PAUSED,
            _S.PR_OPEN,
            _S.DONE,
            _S.FAILED,
            _S.CANCELLED,
            _S.INTERRUPTED,
        }
    ),
    _S.AWAITING_APPROVAL: frozenset({_S.RUNNING, _S.PARKED, _S.CANCELLED, _S.INTERRUPTED}),
    _S.AWAITING_INPUT: frozenset({_S.RUNNING, _S.PARKED, _S.CANCELLED, _S.INTERRUPTED}),
    _S.ESCALATED: frozenset({_S.RUNNING, _S.PARKED, _S.FAILED, _S.CANCELLED, _S.INTERRUPTED}),
    _S.PAUSED: frozenset({_S.RUNNING, _S.FAILED, _S.CANCELLED, _S.INTERRUPTED}),
    _S.PARKED: frozenset({_S.CANCELLED}),
    _S.PR_OPEN: frozenset({_S.DONE}),
}


class InvalidTransition(Exception):
    def __init__(self, current: RunStatus, target: RunStatus) -> None:
        super().__init__(f"run cannot go from {current} to {target}")
        self.current = current
        self.target = target


def check_transition(current: RunStatus, target: RunStatus) -> None:
    if target not in TRANSITIONS.get(current, frozenset()):
        raise InvalidTransition(current, target)


def stages_from(entry: Stage) -> tuple[Stage, ...]:
    return PIPELINE[PIPELINE.index(entry) :]
