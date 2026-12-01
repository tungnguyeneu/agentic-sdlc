"""Mailbox messages at stage boundaries (M9 design decision 5)."""

from pathlib import Path
from typing import Any

from sdlc_contract.client import StageReport
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.publish import Publisher
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.worker.test_approvals_flow import Recorder
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote

T = MessageType
ALLOWLISTS = {Stage.IMPLEMENT: (".sdlc/**", "src/main/**")}


def mail(id: int, type: MessageType, body: str = "", sender: str = "me") -> MailMessage:
    return MailMessage(id=id, type=type, body=body, sender=sender)


class Implement:
    def __init__(self) -> None:
        self.contexts: list[StageContext] = []

    def __call__(self, ctx: StageContext) -> StageReport:
        self.contexts.append(ctx)
        path = ctx.workspace.root / "src" / "main" / "impl.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"implement attempt {ctx.attempt}\n")
        return StageReport(stage=ctx.stage, passed=True)


def _run(
    tmp: Path, mail_after: dict[Stage | None, list[MailMessage]], **job: Any
) -> tuple[RunStatus, RecordingClient, Recorder, Implement]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, autonomy="autonomous", mail_after=mail_after, **job)
    factory = local_workspace_factory(tmp / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    recorder, implement = Recorder(), Implement()
    handlers = {**recorder.handlers(), Stage.IMPLEMENT: implement}
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers=handlers,
        allowlists=ALLOWLISTS,
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None),
    )
    return status, client, recorder, implement


def _started(client: RecordingClient) -> list[Stage]:
    return [args[1] for args in client.names("stage_started")]


def test_info_between_stages_reaches_next_agent_stage(tmp_path: Path) -> None:
    status, client, recorder, _ = _run(tmp_path, {Stage.PLAN: [mail(7, T.INFO, "use UTC")]})
    assert status is RunStatus.DONE
    (tests_ctx,) = recorder.ran(Stage.TESTS)
    assert tests_ctx.feedback is not None
    assert "## Notes from humans" in tests_ctx.feedback and "use UTC" in tests_ctx.feedback
    assert client.settled == [(7, True, "shown to the tests agent")]
    (_title, body) = client.opened[-1]
    assert "## Notes from humans\n\n- use UTC" in body


def test_info_before_the_run_reaches_the_first_stage(tmp_path: Path) -> None:
    status, client, recorder, _ = _run(tmp_path, {None: [mail(1, T.INFO, "prefer records")]})
    assert status is RunStatus.DONE
    (plan_ctx,) = recorder.ran(Stage.PLAN)
    assert plan_ctx.feedback is not None and "prefer records" in plan_ctx.feedback
    assert client.settled == [(1, True, "shown to the plan agent")]


def test_instruction_reenters_implement(tmp_path: Path) -> None:
    status, client, _, implement = _run(tmp_path, {Stage.BUILD: [mail(3, T.INSTRUCTION, "rename the file")]})
    assert status is RunStatus.DONE
    assert len(implement.contexts) == 2
    feedback = implement.contexts[1].feedback
    assert feedback is not None and "## Instruction from a human" in feedback and "rename the file" in feedback
    assert client.settled == [(3, True, "re-entered implement")]
    started = _started(client)
    assert started.count(Stage.BUILD) == 2 and started.count(Stage.IMPLEMENT) == 2
    assert "- rename the file" in client.opened[-1][1]


def test_instruction_before_implement_goes_to_next_stage(tmp_path: Path) -> None:
    status, client, recorder, _ = _run(tmp_path, {Stage.PLAN: [mail(3, T.INSTRUCTION, "test the edge")]})
    assert status is RunStatus.DONE
    (tests_ctx,) = recorder.ran(Stage.TESTS)
    assert tests_ctx.feedback is not None and "test the edge" in tests_ctx.feedback
    assert client.settled == [(3, True, "given to the tests stage")]
    assert _started(client).count(Stage.PLAN) == 1


def test_pause_resume_cancel(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path / "a", {Stage.PLAN: [mail(1, T.PAUSE), mail(2, T.RESUME)]})
    assert status is RunStatus.DONE
    assert client.paused == [True, False]
    assert client.settled == [(1, True, "paused"), (2, True, "resumed")]

    status, client, _, _ = _run(tmp_path / "b", {Stage.PLAN: [mail(1, T.PAUSE), mail(2, T.CANCEL, sender="ann")]})
    assert status is RunStatus.CANCELLED
    assert client.paused == [True]
    assert client.settled == [(1, True, "paused"), (2, True, "cancelled the run")]
    assert client.names("finish_run")[-1][1:] == (RunStatus.CANCELLED, "cancelled by ann")
    assert Stage.TESTS not in _started(client)


def test_paused_worker_waits_for_resume(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, autonomy="autonomous", mail_after={Stage.PLAN: [mail(1, T.PAUSE)]})
    waits: list[tuple[frozenset[MessageType], float]] = []
    inner = client.messages

    def messages(run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        if client.paused == [True]:
            waits.append((types, wait_s))
            if len(waits) == 3:
                client.mailbox.append(mail(2, T.RESUME))
        return inner(run_id, types=types, wait_s=wait_s)

    client.messages = messages  # type: ignore[method-assign]
    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    status = run_worker(1, client, workspace_factory=factory, human=HumanLoop(poll_s=0))
    assert status is RunStatus.DONE
    assert client.paused == [True, False]
    assert waits[0] == (frozenset(MessageType), 0)
    assert len(client.names("heartbeat")) >= 3


def test_second_pause_and_resume_without_pause_rejected(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, {Stage.PLAN: [mail(1, T.PAUSE), mail(2, T.PAUSE), mail(3, T.RESUME)]})
    assert status is RunStatus.DONE
    assert client.settled == [(1, True, "paused"), (2, False, "the run is already paused"), (3, True, "resumed")]


def test_resume_without_pause_rejected(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, {Stage.TESTS: [mail(4, T.RESUME)]})
    assert status is RunStatus.DONE
    assert client.settled == [(4, False, "the run is not paused")]
    assert client.paused == []


def test_unread_notes_rejected_at_end(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, {Stage.SONAR: [mail(9, T.INFO, "too late")]})
    assert status is RunStatus.DONE
    assert client.settled == [(9, False, "no agent stage ran after it")]
    assert "too late" not in client.opened[-1][1]
    finish = [i for i, (name, _) in enumerate(client.calls) if name == "finish_run"][-1]
    settle = [i for i, (name, _) in enumerate(client.calls) if name == "settle_message"][-1]
    assert settle < finish  # settled while the run is still live


def test_info_during_implement_settled(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, autonomy="autonomous")
    received: list[list[str]] = []
    implement = Implement()

    def implement_with_inbox(ctx: StageContext) -> StageReport:
        assert ctx.inbox is not None
        client.mailbox.append(mail(5, T.INFO, "log in UTC", sender="ann"))
        client.mailbox.append(mail(6, T.PAUSE))  # not for the agent: waits for the next boundary
        first = ctx.inbox()
        assert client.settled == []  # read, not yet in the conversation
        for note in first:
            note.sent()
        received.append([n.text for n in first])
        received.append([n.text for n in ctx.inbox()])
        return implement(ctx)

    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    client.mail_after[Stage.IMPLEMENT] = [mail(7, T.RESUME)]
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers={Stage.IMPLEMENT: implement_with_inbox},
        allowlists=ALLOWLISTS,
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None),
    )
    assert status is RunStatus.DONE
    assert received == [["From ann:\n\nlog in UTC"], []]
    assert client.settled[0] == (5, True, "sent to the implement agent during its run")
    assert client.settled[1:] == [(6, True, "paused"), (7, True, "resumed")]
    assert "- log in UTC" in client.opened[-1][1]


def test_info_read_but_never_sent_goes_to_the_next_agent_stage(tmp_path: Path) -> None:
    """The agent stopped (an error, the end of its turns) before the runner sent the note: not lost, not applied."""
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, autonomy="autonomous")
    recorder, implement = Recorder(), Implement()

    def tests_reads_inbox(ctx: StageContext) -> StageReport:
        assert ctx.inbox is not None
        client.mailbox.append(mail(5, T.INFO, "log in UTC", sender="ann"))
        assert [n.text for n in ctx.inbox()] == ["From ann:\n\nlog in UTC"]
        return recorder.handlers()[Stage.TESTS](ctx)

    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    status = run_worker(
        1,
        client,
        workspace_factory=factory,
        handlers={**recorder.handlers(), Stage.TESTS: tests_reads_inbox, Stage.IMPLEMENT: implement},
        allowlists=ALLOWLISTS,
        human=HumanLoop(poll_s=0),
        publisher=Publisher(username=None, token_file=None),
    )
    assert status is RunStatus.DONE
    (impl_ctx,) = implement.contexts
    assert impl_ctx.feedback is not None and "log in UTC" in impl_ctx.feedback
    assert client.settled == [(5, True, "shown to the implement agent")]


def test_gate_stages_get_no_inbox(tmp_path: Path) -> None:
    contexts: list[StageContext] = []

    def record(ctx: StageContext) -> StageReport:
        contexts.append(ctx)
        return StageReport(stage=ctx.stage, passed=True)

    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, autonomy="autonomous")
    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    run_worker(1, client, workspace_factory=factory, handlers={Stage.BUILD: record, Stage.PLAN: record})
    by_stage = {c.stage: c for c in contexts}
    assert by_stage[Stage.PLAN].inbox is not None and by_stage[Stage.BUILD].inbox is None


def test_cancel_settles_the_rest_before_the_run_ends(tmp_path: Path) -> None:
    batch = [mail(1, T.CANCEL), mail(2, T.INFO, "late"), mail(3, T.PAUSE)]
    status, client, _, _ = _run(tmp_path, {Stage.PLAN: batch})
    assert status is RunStatus.CANCELLED
    assert client.settled == [
        (1, True, "cancelled the run"),
        (2, False, "the run was cancelled"),
        (3, False, "the run was cancelled"),
    ]


def test_cancel_rejects_unshown_notes_before_the_run_ends(tmp_path: Path) -> None:
    status, client, _, _ = _run(tmp_path, {Stage.TESTS: [mail(1, T.INFO, "x")], Stage.IMPLEMENT: [mail(2, T.CANCEL)]})
    assert status is RunStatus.CANCELLED
    assert (1, True, "shown to the implement agent") in client.settled
    status, client, _, _ = _run(tmp_path / "b", {Stage.SONAR: [mail(1, T.INFO, "x"), mail(2, T.CANCEL)]})
    assert client.settled == [(2, True, "cancelled the run"), (1, False, "no agent stage ran after it")]


def test_messages_while_paused(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    client = RecordingClient(repository_url=url, autonomy="autonomous", mail_after={Stage.PLAN: [mail(1, T.PAUSE)]})
    inner = client.messages
    sent = False

    def messages(run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        nonlocal sent
        if client.paused == [True] and not sent:  # posted while the run waits paused
            sent = True
            client.mailbox += [mail(2, T.PAUSE), mail(3, T.INSTRUCTION, "test the edge"), mail(4, T.RESUME)]
        return inner(run_id, types=types, wait_s=wait_s)

    client.messages = messages  # type: ignore[method-assign]
    recorder = Recorder()
    factory = local_workspace_factory(tmp_path / "work", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    status = run_worker(1, client, workspace_factory=factory, handlers=recorder.handlers(), human=HumanLoop(poll_s=0))
    assert status is RunStatus.DONE
    assert client.paused == [True, False]
    assert client.settled == [
        (1, True, "paused"),
        (2, False, "the run is already paused"),
        (3, True, "given to the tests stage"),
        (4, True, "resumed"),
    ]
    (tests_ctx,) = recorder.ran(Stage.TESTS)
    assert tests_ctx.feedback is not None and "test the edge" in tests_ctx.feedback
