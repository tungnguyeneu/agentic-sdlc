"""Sonar gate (architecture §5.1): plain code over the scanner's task file and the server's issues.

Any open issue on the run's changed lines fails the gate, all types and severities. File-level issues count when the
run added the file. Hotspots never fail it; they are listed for the pre-PR approval. Only `ceTaskId` is read from
`report-task.txt`: the server is always the configured one, never a URL from the file.
"""

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.gates.base import GateResult
from app.gates.reports.xmlsafe import ReportRejected
from app.gates.sonar_api import MAX_PAGES, PAGE_SIZE, SonarHotspot, SonarIssue

MAX_REPORT_TASK_BYTES = 64 * 1024
TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_ISSUES = PAGE_SIZE * MAX_PAGES  # 10,000: what the issues API serves
MAX_FEEDBACK_ITEMS = 200


def parse_report_task(path: Path) -> str:
    """The analysis task id from the scanner's `report-task.txt`."""
    if path.is_symlink() or not path.is_file():
        raise ReportRejected("report-task.txt is not a regular file")
    if path.stat().st_size > MAX_REPORT_TASK_BYTES:
        raise ReportRejected("report-task.txt too large")
    for line in path.read_bytes().decode("utf-8", "replace").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "ceTaskId":
            task_id = value.strip()
            if TASK_ID.match(task_id):
                return task_id
            break
    raise ReportRejected("report-task.txt has no valid ceTaskId")


def issues_on_changed_lines(
    issues: Sequence[SonarIssue], changed: Mapping[str, set[int]], added: set[str]
) -> list[SonarIssue]:
    kept: list[SonarIssue] = []
    for issue in issues:
        if issue.path is None:
            continue
        if issue.start_line is None:
            if issue.path in added:
                kept.append(issue)
            continue
        lines = changed.get(issue.path, set())
        end = issue.end_line if issue.end_line is not None else issue.start_line
        if any(n in lines for n in range(issue.start_line, end + 1)):
            kept.append(issue)
    return kept


def hotspots_on_changed_lines(hotspots: Sequence[SonarHotspot], changed: Mapping[str, set[int]]) -> list[SonarHotspot]:
    return [h for h in hotspots if h.path is not None and h.line is not None and h.line in changed.get(h.path, set())]


def _where(path: str | None, line: int | None) -> str:
    return f"{path}:{line}" if line is not None else f"{path}"


def sonar_verdict(kept: Sequence[SonarIssue], total: int, gate_status: str) -> GateResult:
    if total > MAX_ISSUES:
        summary = f"sonar: too many open issues to read ({total})"
        body = f"{summary}. Fix the project's existing issues or narrow the analysis.\n"
        return GateResult(gate="sonar", passed=False, summary=summary, feedback_md=f"## Sonar\n\n{body}")
    if not kept:
        summary = f"sonar: 0 issue(s) on changed lines (quality gate {gate_status})"
        return GateResult(gate="sonar", passed=True, summary=summary)
    lines = [
        f"- {_where(i.path, i.start_line)}: {i.message} [{i.rule}, {i.severity}]" for i in kept[:MAX_FEEDBACK_ITEMS]
    ]
    if len(kept) > MAX_FEEDBACK_ITEMS:
        lines.append(f"... and {len(kept) - MAX_FEEDBACK_ITEMS} more")
    summary = f"sonar: {len(kept)} issue(s) on changed lines"
    body = "Sonar reports these open issues on lines this run changed:\n\n" + "\n".join(lines) + "\n"
    return GateResult(gate="sonar", passed=False, summary=summary, feedback_md=f"## Sonar\n\n{body}")


def hotspots_md(hotspots: Sequence[SonarHotspot]) -> str:
    lines = [f"- {_where(h.path, h.line)}: {h.message} [{h.rule}]" for h in hotspots]
    intro = "Review these at the pre-PR approval; they do not fail the Sonar gate.\n\n"
    return "# Security hotspots on changed lines\n\n" + intro + "\n".join(lines) + "\n"
