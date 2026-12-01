import pytest

from sdlc_contract.clock import utcnow
from sdlc_contract.states import (
    ACTIVE,
    PIPELINE,
    TERMINAL,
    TRANSITIONS,
    InvalidTransition,
    RunStatus,
    Stage,
    check_transition,
    stages_from,
)


def test_every_status_has_a_row() -> None:
    assert set(TRANSITIONS) == set(RunStatus) - TERMINAL


def test_terminal_states_have_no_exit() -> None:
    for current in TERMINAL:
        for target in RunStatus:
            with pytest.raises(InvalidTransition):
                check_transition(current, target)


def test_happy_path_is_allowed() -> None:
    check_transition(RunStatus.QUEUED, RunStatus.RUNNING)
    check_transition(RunStatus.RUNNING, RunStatus.PR_OPEN)
    check_transition(RunStatus.PR_OPEN, RunStatus.DONE)
    check_transition(RunStatus.RUNNING, RunStatus.DONE)


def test_queued_cannot_jump_to_done() -> None:
    with pytest.raises(InvalidTransition) as exc:
        check_transition(RunStatus.QUEUED, RunStatus.DONE)
    assert exc.value.current is RunStatus.QUEUED
    assert exc.value.target is RunStatus.DONE


def test_active_and_terminal_are_disjoint() -> None:
    assert not (ACTIVE & TERMINAL)
    assert RunStatus.QUEUED not in ACTIVE | TERMINAL


def test_stages_from_implement() -> None:
    stages = stages_from(Stage.IMPLEMENT)
    assert stages[0] == Stage.IMPLEMENT
    assert len(stages) == 7


def test_pipeline_order() -> None:
    assert PIPELINE[0] == Stage.PLAN
    assert PIPELINE[-1] == Stage.PR
    assert len(PIPELINE) == 9


def test_utcnow_is_aware() -> None:
    assert utcnow().tzinfo is not None


def test_escalated_can_park() -> None:
    check_transition(RunStatus.ESCALATED, RunStatus.PARKED)


def test_paused_can_fail() -> None:
    check_transition(RunStatus.PAUSED, RunStatus.FAILED)
