"""Test-only ControlPlaneClient and Workspace fakes."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.core.states import RunStatus, Stage
from app.worker.client import JobSpec, StageReport
from app.workspace.base import ChangedPath


class RecordingClient:
    def __init__(
        self,
        entry_stage: Stage = Stage.PLAN,
        config: Mapping[str, Any] | None = None,
        *,
        repository_url: str = "file:///r.git",
        base_branch: str = "main",
    ) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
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
        )

    def get_job(self, run_id: int) -> JobSpec:
        self.calls.append(("get_job", (run_id,)))
        return self.job

    def stage_started(self, run_id: int, stage: Stage) -> None:
        self.calls.append(("stage_started", (run_id, stage)))

    def stage_finished(self, run_id: int, report: StageReport) -> None:
        self.calls.append(("stage_finished", (run_id, report)))

    def log(self, run_id: int, stage: Stage | None, level: str, text: str) -> None:
        self.calls.append(("log", (run_id, stage, level, text)))

    def heartbeat(self, run_id: int) -> None:
        self.calls.append(("heartbeat", (run_id,)))

    def put_artifact(self, run_id: int, name: str, content: bytes) -> int:
        self.calls.append(("put_artifact", (run_id, name, content)))
        return sum(1 for c in self.calls if c[0] == "put_artifact" and c[1][1] == name)

    def finish_run(self, run_id: int, status: RunStatus, error: str | None = None) -> None:
        self.calls.append(("finish_run", (run_id, status, error)))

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

    def clone(self, url: str, base_branch: str) -> str:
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
