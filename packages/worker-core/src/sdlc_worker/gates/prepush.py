"""Pre-push gate (architecture §12.2): diff gate against the push base plus a secret scan of added lines."""

from collections.abc import Sequence

from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.diff import check_diff
from sdlc_worker.gates.secrets import scan_text
from sdlc_worker.workspace.base import Workspace


def pre_push_gate(
    ws: Workspace,
    base: str,
    *,
    allowed: Sequence[str],
    protected: Sequence[str],
    secret_values: Sequence[str],
    ignorable: Sequence[str] = (),
) -> GateResult:
    diff = check_diff(ws, base, allowed=allowed, protected=protected, ignorable=ignorable)
    findings = [*diff.findings, *scan_text(ws.added_text(base), secret_values)]
    if findings:
        return GateResult(
            gate="pre-push", passed=False, summary=f"{len(findings)} problem(s)", findings=tuple(findings)
        )
    return GateResult(gate="pre-push", passed=True, summary="pre-push ok")
