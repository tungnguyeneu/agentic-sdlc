"""Workspace interface (worker side, architecture §11)."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class ChangedPath:
    status: str  # A, M, D, T
    path: str  # repo-relative POSIX path
    new_mode: str  # e.g. 100644, 100755, 120000 (symlink), 160000 (submodule), 000000 (deleted)


class Workspace(Protocol):
    @property
    def root(self) -> Path: ...

    def clone(self, url: str, base_branch: str) -> str: ...

    def create_branch(self, name: str) -> None: ...

    def head(self) -> str: ...

    def stage_all(self) -> None: ...

    def commit_checkpoint(self, message: str) -> str: ...

    def reset_to(self, sha: str) -> None: ...

    def is_ancestor(self, sha: str) -> bool: ...

    def changed_paths(self, base: str) -> list[ChangedPath]: ...

    def added_text(self, base: str) -> str: ...
