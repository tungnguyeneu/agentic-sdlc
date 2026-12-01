"""Diff gate: what a stage changed must stay inside its allowlist (architecture §3, §11, §12.2).

Runs on the staged diff against the last checkpoint. Plain code; no LLM.
"""

import os
from collections.abc import Sequence

from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.paths import ALWAYS_PROTECTED, glob_match, matches_any
from sdlc_worker.workspace.base import ChangedPath, Workspace

SYMLINK = "120000"
GITLINK = "160000"


def _symlink_escapes(ws: Workspace, change: ChangedPath) -> bool:
    """Absolute targets are refused; relative ones are resolved through any chain of links."""
    link = ws.root / change.path
    if os.path.isabs(os.readlink(link)):
        return True
    root = os.path.realpath(ws.root)
    resolved = os.path.realpath(link)
    return resolved != root and not resolved.startswith(root + os.sep)


def _ignorable(path: str, patterns: Sequence[str]) -> bool:
    """git lists a wholly ignored directory as `dir/`; `dir/**` covers it."""
    if path.endswith("/"):
        directory = path.rstrip("/")
        return any(glob_match(directory, p.removesuffix("/**")) for p in patterns if p.endswith("/**"))
    return any(glob_match(path, p) for p in patterns)


def check_diff(
    ws: Workspace,
    base: str,
    *,
    allowed: Sequence[str],
    protected: Sequence[str] = (),
    ignorable: Sequence[str] = (),
) -> GateResult:
    """`ignorable`: globs of untracked or ignored files that may stay on disk (build outputs, from the stack pack)."""
    if not ws.is_ancestor(base):
        finding = f"history rewritten: {base} is not an ancestor of HEAD"
        return GateResult(gate="diff", passed=False, summary="1 problem(s)", findings=(finding,))
    protected_all = (*ALWAYS_PROTECTED, *protected)
    allowed_list = list(allowed)
    changes = ws.changed_paths(base)
    findings: list[str] = []
    for change in changes:
        if matches_any(change.path, protected_all):
            findings.append(f"protected: {change.path}")
        elif not matches_any(change.path, allowed_list):
            findings.append(f"not allowed: {change.path}")
        if change.new_mode == GITLINK:
            findings.append(f"submodule: {change.path}")
        elif change.new_mode == SYMLINK and _symlink_escapes(ws, change):
            findings.append(f"symlink outside repository: {change.path}")
    for path in ws.untracked_or_ignored():
        if not _ignorable(path, ignorable):
            findings.append(f"untracked or ignored: {path}")
    if findings:
        return GateResult(gate="diff", passed=False, summary=f"{len(findings)} problem(s)", findings=tuple(findings))
    return GateResult(gate="diff", passed=True, summary=f"diff ok ({len(changes)} paths)")
