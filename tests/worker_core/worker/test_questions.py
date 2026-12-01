"""Agent questions to the human (M6 design decision 12)."""

from pathlib import Path
from typing import Any

import pytest

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.human import Decision, HumanDecision, RequestKind
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import MAX_QUESTIONS_PER_STAGE, AgentQuestion, StageContext, StageOutcome, run_worker
from sdlc_worker.workspace.base import Workspace
from tests.worker_core.worker.fakes import FakeWorkspace, RecordingClient

QUESTION = AgentQuestion("Which port?", ("8080", "9090"))


@pytest.fixture
def factory(tmp_path: Path) -> Any:
    def make(job: JobSpec) -> Workspace:
        return FakeWorkspace(tmp_path / "repo")

    return make


class Asker:
    """IMPLEMENT asks `asks` questions, then passes."""

    def __init__(self, asks: int) -> None:
        self.asks = asks
        self.contexts: list[StageContext] = []

    def __call__(self, ctx: StageContext) -> StageOutcome:
        self.contexts.append(ctx)
        if len(self.contexts) <= self.asks:
            report = StageReport(stage=ctx.stage, passed=False, summary=f"needs input: {QUESTION.question}")
            return StageOutcome(report, question=QUESTION)
        return StageOutcome(StageReport(stage=ctx.stage, passed=True))


def _answer(text: str = "8080") -> HumanDecision:
    return HumanDecision(Decision.ANSWER, answer=text, actor="me")


def test_question_answered_reruns_stage(factory: Any) -> None:
    client = RecordingClient(autonomy="autonomous", decisions=[_answer()], config={"retry_caps": {"global": 0}})
    asker = Asker(1)
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: asker}, human=HumanLoop(0))
    assert status is RunStatus.DONE  # a gate failure would have hit the global cap of 0
    assert len(asker.contexts) == 2
    feedback = asker.contexts[1].feedback
    assert feedback is not None
    assert "## Answer from a human" in feedback and "Which port?" in feedback and "8080" in feedback
    (request,) = client.requests
    assert (request.kind, request.stage, request.question, request.choices) == (
        RequestKind.QUESTION,
        Stage.IMPLEMENT,
        "Which port?",
        ("8080", "9090"),
    )
    assert request.options == (Decision.ANSWER, Decision.ABORT)
    implement = [a[1] for a in client.names("stage_finished") if a[1].stage is Stage.IMPLEMENT]
    assert [r.passed for r in implement] == [False, True]


def test_question_cap_and_no_human_fail(factory: Any) -> None:
    client = RecordingClient(autonomy="autonomous", decisions=[_answer()] * MAX_QUESTIONS_PER_STAGE)
    asker = Asker(MAX_QUESTIONS_PER_STAGE + 1)
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: asker}, human=HumanLoop(0))
    assert status is RunStatus.FAILED
    assert len(client.requests) == MAX_QUESTIONS_PER_STAGE
    assert client.names("finish_run")[-1] == (1, RunStatus.FAILED, "needs input: Which port?")

    client = RecordingClient()
    status = run_worker(1, client, workspace_factory=factory, handlers={Stage.IMPLEMENT: Asker(1)}, human=None)
    assert status is RunStatus.FAILED
    assert client.requests == []
    assert client.names("finish_run")[-1] == (1, RunStatus.FAILED, "needs input: Which port?")
