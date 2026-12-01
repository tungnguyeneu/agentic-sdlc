"""ControlPlaneClient: the worker's only way to talk to the control plane (architecture §9).

Implementations: in-process (dev, app/launcher/inprocess_client.py) and HTTP (Docker/Kubernetes, M8).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sdlc_contract.human import HumanReply, HumanRequest
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.states import RunStatus, Stage


@dataclass(frozen=True)
class JobSpec:
    run_id: int
    job_id: int
    work_item_id: int
    repository_url: str
    base_branch: str
    run_branch: str
    request_text: str
    entry_stage: Stage
    config: Mapping[str, Any]
    stack: str = "java"
    build_tool: str | None = None
    autonomy: str = "supervised"  # repository.autonomy_level: which approvals the run asks for
    kind: str = "initial"  # job.kind: a follow-up job starts from the pushed run branch (M9)
    previous: str = ""  # earlier DONE jobs of the work item (request, PR text, review findings), for the prompts


@dataclass(frozen=True)
class StageReport:
    stage: Stage
    passed: bool
    summary: str | None = None
    checkpoint_sha: str | None = None
    input_tokens: int | None = None  # agent stages only (M4); None for code stages
    output_tokens: int | None = None
    cost_usd: float | None = None


class ControlPlaneClient(Protocol):
    def get_job(self, run_id: int) -> JobSpec: ...

    def stage_started(self, run_id: int, stage: Stage) -> None: ...

    def stage_finished(self, run_id: int, report: StageReport) -> None: ...

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None: ...

    def heartbeat(self, run_id: int) -> None: ...

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        """Store a run artifact (e.g. `feedback-1.md`) outside the repository; returns its version (1, 2, ...)."""
        ...

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        """`status` is DONE, FAILED, ESCALATED, or CANCELLED (a mailbox `cancel`)."""
        ...

    def request_human(self, run_id: int, request: HumanRequest) -> int:
        """Ask a human (the run moves to the request's wait state); returns the request id."""
        ...

    def human_reply(self, run_id: int, request_id: int, *, wait_s: float) -> HumanReply:
        """The request's state, waiting up to `wait_s` seconds for it to leave `pending`."""
        ...

    def open_pr(self, run_id: int, *, title: str, body: str) -> str | None:
        """Create or update the PR for the run branch (control plane token); the run moves to PR_OPEN.
        Returns the PR URL, or None when no Git host API is configured or the repository is not on it."""
        ...

    def messages(self, run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        """Deliver the work item's pending messages of these types to this run, oldest first; when there are none,
        wait up to `wait_s` seconds (at most 30) for one. Every delivered message must be settled."""
        ...

    def settle_message(self, run_id: int, message_id: int, *, applied: bool, note: str) -> None:
        """A delivered message is applied or rejected; the note says what it did or why not."""
        ...

    def set_paused(self, run_id: int, paused: bool) -> None:
        """A mailbox `pause` moves the run RUNNING -> PAUSED; `resume` moves it back."""
        ...

    def next_run(self, run_id: int, *, wait_s: float) -> int | None:
        """After this run ended DONE: wait up to `wait_s` seconds for a QUEUED run of the same work item and claim it
        for this worker (the run token moves to it). Returns its id, or None."""
        ...
