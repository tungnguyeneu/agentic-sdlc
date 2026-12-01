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

    @property
    def state_dir(self) -> Path:
        """Per-run directory outside the repository (logs, askpass); never committed."""
        ...

    def clone(self, url: str, base_branch: str, *, username: str | None = None, token_file: Path | None = None) -> str:
        """Clone `base_branch`; a token, if any, comes from `token_file` through GIT_ASKPASS."""
        ...

    def create_branch(self, name: str) -> None: ...

    def head(self) -> str: ...

    def stage_all(self) -> None: ...

    def commit_checkpoint(self, message: str) -> str: ...

    def reset_to(self, sha: str) -> None: ...

    def is_ancestor(self, sha: str) -> bool: ...

    def changed_paths(self, base: str) -> list[ChangedPath]: ...

    def added_text(self, base: str) -> str: ...

    def changed_lines(self, base: str) -> dict[str, set[int]]: ...

    def diff_text(self, base: str, *, max_chars: int) -> tuple[str, bool]:
        """The unified diff of HEAD against `base` (for the reviewer), cut at `max_chars`; True when cut."""
        ...

    def untracked_or_ignored(self) -> list[str]: ...

    def squash(self, onto: str, message: str) -> str: ...

    def push(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> None: ...

    def read_at(self, rev: str, path: str, *, max_bytes: int) -> bytes | None:
        """The file's bytes at `rev` (at most `max_bytes + 1`, so a caller sees it was cut); None if absent."""
        ...

    def fetch(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> str:
        """Fetch `branch` from `url` into `refs/sdlc/remote`; returns its SHA."""
        ...

    def fast_forward(self, sha: str) -> None:
        """Move HEAD to `sha` when HEAD is its ancestor (`merge --ff-only`); raises otherwise."""
        ...

    def merge_base(self, a: str, b: str) -> str:
        """The best common ancestor of two commits (`git merge-base`)."""
        ...
