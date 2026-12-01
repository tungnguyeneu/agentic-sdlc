"""Human request kinds, options and re-entry stages (pure definitions, no DB)."""

from sdlc_contract.human import (
    ENDING,
    WAIT_STATUS,
    Decision,
    RequestKind,
    allowed_reentry,
    required_approvals,
)
from sdlc_contract.states import PIPELINE, RunStatus, Stage


def test_wait_status_and_reentry() -> None:
    assert WAIT_STATUS[RequestKind.QUESTION] is RunStatus.AWAITING_INPUT
    assert WAIT_STATUS[RequestKind.MANUAL_FIX] is RunStatus.ESCALATED
    assert WAIT_STATUS[RequestKind.PLAN] is RunStatus.AWAITING_APPROVAL
    assert set(WAIT_STATUS) == set(RequestKind)
    rc = Decision.REQUEST_CHANGES
    assert allowed_reentry(RequestKind.PRE_PR, rc, Stage.PR) == (Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT)
    assert allowed_reentry(RequestKind.PLAN, rc, Stage.PLAN) == (Stage.PLAN,)
    assert allowed_reentry(RequestKind.TESTS, rc, Stage.TESTS) == (Stage.PLAN, Stage.TESTS)
    assert (
        allowed_reentry(RequestKind.ESCALATION, Decision.RETRY, Stage.SONAR)
        == PIPELINE[: PIPELINE.index(Stage.SONAR) + 1]
    )
    assert Stage.PR not in allowed_reentry(RequestKind.MANUAL_FIX, Decision.RESUME, Stage.PR)
    assert allowed_reentry(RequestKind.PLAN, Decision.APPROVE, Stage.PLAN) == ()
    assert frozenset({Decision.REJECT, Decision.ABORT}) == ENDING


def test_required_approvals() -> None:
    assert required_approvals("supervised", False) == {RequestKind.PLAN, RequestKind.TESTS, RequestKind.PRE_PR}
    assert required_approvals("standard", False) == {RequestKind.PLAN, RequestKind.PRE_PR}
    assert required_approvals("autonomous", False) == frozenset()
    assert required_approvals("autonomous", True) == {RequestKind.TESTS}
    assert required_approvals("standard", True) == {RequestKind.PLAN, RequestKind.TESTS, RequestKind.PRE_PR}


def test_required_approvals_without_plan() -> None:
    assert required_approvals("supervised", False, approve_plan=False) == {RequestKind.TESTS, RequestKind.PRE_PR}
    assert required_approvals("standard", False, approve_plan=False) == {RequestKind.PRE_PR}
    assert required_approvals("autonomous", True, approve_plan=False) == {RequestKind.TESTS}
