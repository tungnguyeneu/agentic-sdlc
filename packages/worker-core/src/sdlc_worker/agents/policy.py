"""What an agent's tools may touch (architecture §4): checked before every action, re-checked by the diff gate.

Pure code with no SDK import. A check returns a denial reason, or None when the action is allowed.
"""

import os
from collections.abc import Sequence
from pathlib import Path

from sdlc_worker.gates.paths import ALWAYS_PROTECTED, matches_any

DENIED_ARGUMENT_PREFIXES = ("--output", "--ext-diff", "--textconv", "--exec", "--init-script")


class PathPolicy:
    def __init__(self, root: Path, *, writable: Sequence[str], protected: Sequence[str]) -> None:
        self._root = os.path.realpath(root)
        self._writable = list(writable)
        self._protected = [*ALWAYS_PROTECTED, *protected]

    def _lexical(self, path: str) -> str:
        """Absolute, normalised, without resolving symlinks."""
        joined = path if os.path.isabs(path) else os.path.join(self._root, path)
        return os.path.normpath(joined)

    def _inside(self, path: str) -> bool:
        return path == self._root or path.startswith(self._root + os.sep)

    def _relative(self, path: str) -> str | None:
        """The repository-relative path, or None when the path (after resolving symlinks) leaves the repository."""
        lexical = self._lexical(path)
        if not self._inside(lexical) or not self._inside(os.path.realpath(lexical)):
            return None
        return os.path.relpath(lexical, self._root)

    def check_read(self, path: str) -> str | None:
        if self._relative(path) is None:
            return f"outside repository: {path}"
        return None

    def check_write(self, path: str) -> str | None:
        rel = self._relative(path)
        if rel is None:
            return f"outside repository: {path}"
        if rel == ".git" or rel.startswith(".git/"):
            return f"protected: {rel}"
        current = self._root
        for part in Path(rel).parts:
            current = os.path.join(current, part)
            if os.path.islink(current):
                return f"symlink: {rel}"
        if matches_any(rel, self._protected):
            return f"protected: {rel}"
        if rel == "." or not matches_any(rel, self._writable):
            return f"not allowed in this stage: {rel}"
        return None


class CommandPolicy:
    def __init__(self, prefixes: Sequence[Sequence[str]]) -> None:
        self._prefixes = [tuple(p) for p in prefixes if p]

    def check(self, argv: Sequence[str]) -> str | None:
        if not argv:
            return "empty command"
        args = tuple(argv)
        if not any(args[: len(p)] == p for p in self._prefixes):
            return f"command not allowed: {' '.join(args[:2])}"
        for arg in args[1:]:
            if arg.startswith(DENIED_ARGUMENT_PREFIXES):
                return f"argument not allowed: {arg}"
        return None
