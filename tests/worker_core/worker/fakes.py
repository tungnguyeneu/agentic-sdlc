"""Test-only ControlPlaneClient and Workspace fakes."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.human import HumanDecision, HumanReply, HumanRequest, RequestStatus
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.states import RunStatus, Stage
from sdlc_worker.workspace.base import ChangedPath

# A scripted reply: a decision, a request status, or a function of the request that returns one (to act in between,
# e.g. push a human commit before answering).
Scripted = HumanDecision | RequestStatus | Callable[[HumanRequest], "HumanDecision | RequestStatus"]


class RecordingClient:
    def __init__(
        self,
        entry_stage: Stage = Stage.PLAN,
        config: Mapping[str, Any] | None = None,
        *,
        repository_url: str = "file:///r.git",
        base_branch: str = "main",
        autonomy: str = "supervised",
        decisions: list[Scripted] | None = None,
        pr_url: str | None = "http://localhost:3000/sdlc/r/pulls/1",
        kind: str = "initial",
        mail_after: Mapping[Stage | None, list[MailMessage]] | None = None,
    ) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.decisions = list(decisions or [])  # scripted replies, consumed in order
        self.requests: list[HumanRequest] = []
        self.opened: list[tuple[str, str]] = []
        self.pr_url = pr_url
        # Scripted mailbox: the messages under a stage are posted once that stage finished (None: before the run).
        self.mail_after = {stage: list(mail) for stage, mail in (mail_after or {}).items()}
        self.mailbox: list[MailMessage] = list(self.mail_after.pop(None, []))
        self.settled: list[tuple[int, bool, str]] = []
        self.paused: list[bool] = []
        self.ended = False  # like the internal API: an ended run's token can no longer settle messages
        self.job = JobSpec(
            run_id=1,
            job_id=1,
            work_item_id=1,
            repository_url=repository_url,
            base_branch=base_branch,
            run_branch="agent/wi-1",
            request_text="add x",
            entry_stage=entry_stage,
            config=config or {},
            autonomy=autonomy,
            kind=kind,
        )

    def get_job(self, run_id: int) -> JobSpec:
        self.calls.append(("get_job", (run_id,)))
        return self.job

    def stage_started(self, run_id: int, stage: Stage) -> None:
        self.calls.append(("stage_started", (run_id, stage)))

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        self.calls.append(("stage_finished", (run_id, report)))
        self.mailbox.extend(self.mail_after.pop(report.stage, []))

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        self.calls.append(("log", (run_id, stage, level, text)))

    def heartbeat(self, run_id: int) -> None:
        self.calls.append(("heartbeat", (run_id,)))

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        self.calls.append(("put_artifact", (run_id, name, content)))
        return sum(1 for c in self.calls if c[0] == "put_artifact" and c[1][1] == name)

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        self.calls.append(("finish_run", (run_id, status, error)))
        self.ended = True

    def request_human(self, run_id: int, request: HumanRequest) -> int:
        self.calls.append(("request_human", (run_id, request)))
        self.requests.append(request)
        return len(self.requests)

    def human_reply(self, run_id: int, request_id: int, *, wait_s: float) -> HumanReply:
        self.calls.append(("human_reply", (run_id, request_id, wait_s)))
        if not self.decisions:
            raise AssertionError(f"no scripted reply for request {request_id}: {self.requests[-1]}")
        scripted = self.decisions.pop(0)
        if callable(scripted):
            scripted = scripted(self.requests[request_id - 1])
        if isinstance(scripted, RequestStatus):
            return HumanReply(scripted)
        return HumanReply(RequestStatus.DECIDED, scripted)

    def open_pr(self, run_id: int, *, title: str, body: str) -> str | None:
        self.calls.append(("open_pr", (run_id, title, body)))
        self.opened.append((title, body))
        return self.pr_url

    def messages(self, run_id: int, *, types: frozenset[MessageType], wait_s: float = 0.0) -> list[MailMessage]:
        self.calls.append(("messages", (run_id, types, wait_s)))
        out = [m for m in self.mailbox if m.type in types]
        self.mailbox = [m for m in self.mailbox if m.type not in types]
        return out

    def settle_message(self, run_id: int, message_id: int, *, applied: bool, note: str) -> None:
        self.calls.append(("settle_message", (run_id, message_id, applied, note)))
        if self.ended:
            raise RuntimeError("409: run has ended")
        self.settled.append((message_id, applied, note))

    def set_paused(self, run_id: int, paused: bool) -> None:
        self.calls.append(("set_paused", (run_id, paused)))
        self.paused.append(paused)

    def next_run(self, run_id: int, *, wait_s: float) -> int | None:
        self.calls.append(("next_run", (run_id, wait_s)))
        return None

    def names(self, method: str) -> list[tuple[Any, ...]]:
        return [args for name, args in self.calls if name == method]


class FakeWorkspace:
    """No git: every checkpoint is a new fake SHA and the diff is always empty."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._commits = 0
        self.resets: list[str] = []

    @property
    def root(self) -> Path:
        return self._root

    @property
    def state_dir(self) -> Path:
        return self._root.parent / "state"

    def clone(self, url: str, base_branch: str, *, username: str | None = None, token_file: Path | None = None) -> str:
        self._root.mkdir(parents=True, exist_ok=True)
        return self.head()

    def create_branch(self, name: str) -> None:
        pass

    def head(self) -> str:
        return f"{self._commits:040x}"

    def stage_all(self) -> None:
        pass

    def commit_checkpoint(self, message: str) -> str:
        self._commits += 1
        return self.head()

    def reset_to(self, sha: str) -> None:
        self.resets.append(sha)

    def is_ancestor(self, sha: str) -> bool:
        return True

    def changed_paths(self, base: str) -> list[ChangedPath]:
        return []

    def added_text(self, base: str) -> str:
        return ""

    def changed_lines(self, base: str) -> dict[str, set[int]]:
        return {}

    def diff_text(self, base: str, *, max_chars: int) -> tuple[str, bool]:
        return "", False

    def untracked_or_ignored(self) -> list[str]:
        return []

    def squash(self, onto: str, message: str) -> str:
        return self.head()

    def push(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> None:
        pass

    def fetch(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> str:
        return self.head()

    def fast_forward(self, sha: str) -> None:
        pass

    def merge_base(self, a: str, b: str) -> str:
        return a

    def read_at(self, rev: str, path: str, *, max_bytes: int) -> bytes | None:
        return None
