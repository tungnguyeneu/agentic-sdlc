"""Review verdict (architecture §3 stage 7, M5 design decision 4): plain code over the reviewer's validated JSON.

Blocking findings and acceptance criteria marked not met fail the stage; suggestions are information only.
"""

from sdlc_worker.agents.review import ReviewDoc, ReviewFinding
from sdlc_worker.gates.base import GateResult


def _where(finding: ReviewFinding) -> str:
    if not finding.file:
        return "(general)"
    return f"{finding.file}:{finding.line}" if finding.line is not None else finding.file


def _finding_line(finding: ReviewFinding) -> str:
    detail = f" — {finding.detail}" if finding.detail else ""
    return f"- {_where(finding)}: {finding.title}{detail}"


def review_verdict(doc: ReviewDoc) -> GateResult:
    blocking = [f for f in doc.findings if f.severity == "blocking"]
    suggestions = len(doc.findings) - len(blocking)
    not_met = [c for c in doc.criteria if c.status == "not_met"]
    if not blocking and not not_met:
        met = len(doc.criteria)
        summary = f"review: 0 blocking, {suggestions} suggestion(s); {met}/{met} criteria met"
        return GateResult(gate="review", passed=True, summary=summary)
    lines = [_finding_line(f) for f in blocking]
    lines += [f"- {c.id} not met: {c.evidence or '(no evidence given)'}" for c in not_met]
    summary = f"review: {len(blocking)} blocking finding(s), {len(not_met)} criteria not met"
    body = "The reviewer found these problems:\n\n" + "\n".join(lines) + "\n"
    return GateResult(gate="review", passed=False, summary=summary, feedback_md=f"## Review\n\n{body}")
