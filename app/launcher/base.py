"""RunLauncher: starts a worker for a claimed run (architecture §2)."""

from typing import Protocol


class RunLauncher(Protocol):
    def has_capacity(self) -> bool: ...

    def launch(self, run_id: int) -> None: ...

    def shutdown(self, wait: bool) -> None: ...
