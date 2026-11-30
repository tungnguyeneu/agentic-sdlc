"""Diff gate: what a stage changed must stay inside its allowlist (architecture §3, §11, §12.2).

Runs on the staged diff against the last checkpoint. Plain code; no LLM.
"""

import os
from collections.abc import Sequence

from app.gates.base import GateResult
from app.gates.paths import ALWAYS_PROTECTED, matches_any
from app.workspace.base import ChangedPath, Workspace

SYMLINK = "120000"
GITLINK = "160000"


def _symlink_escapes(ws: Workspace, change: ChangedPath) -> bool:
    link = ws.root / change.path
    target = os.readlink(link)
    if os.path.isabs(target):
        return True
    root = os.path.normpath(ws.root)
    resolved = os.path.normpath(os.path.join(root, os.path.dirname(change.path), target))
    return resolved != root and not resolved.startswith(root + os.sep)


def check_diff(ws: Workspace, base: str, *, allowed: Sequence[str], protected: Sequence[str] = ()) -> GateResult:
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
    if findings:
        return GateResult(gate="diff", passed=False, summary=f"{len(findings)} problem(s)", findings=tuple(findings))
    return GateResult(gate="diff", passed=True, summary=f"diff ok ({len(changes)} paths)")
