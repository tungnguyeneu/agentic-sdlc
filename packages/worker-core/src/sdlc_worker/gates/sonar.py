"""Sonar gate (architecture §5.1): plain code over the scanner's task file and the server's issues.

Any open issue on the run's changed lines fails the gate, all types and severities. File-level issues count when the
run added the file. Hotspots never fail it; they are listed for the pre-PR approval. Only `ceTaskId` is read from
`report-task.txt`: the server is always the configured one, never a URL from the file.
"""

import fcntl
import re
import shutil
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.gates import GateContext, _fail, _output_section, run_gate_command
from sdlc_worker.gates.paths import glob_match
from sdlc_worker.gates.process import CommandResult
from sdlc_worker.gates.reports.xmlsafe import ReportRejected
from sdlc_worker.gates.sonar_api import MAX_PAGES, PAGE_SIZE, SonarClient, SonarError, SonarHotspot, SonarIssue
from sdlc_worker.stacks.base import SonarScan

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
        start = issue.start_line
        end = issue.end_line if issue.end_line is not None else start
        if any(start <= n <= end for n in lines):  # never iterate the server's range: it is untrusted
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
        f"- {_where(i.path, i.start_line)}: {i.message} [{', '.join(filter(None, (i.rule, i.severity)))}]"
        for i in kept[:MAX_FEEDBACK_ITEMS]
    ]
    if len(kept) > MAX_FEEDBACK_ITEMS:
        lines.append(f"... and {len(kept) - MAX_FEEDBACK_ITEMS} more")
    summary = f"sonar: {len(kept)} issue(s) on changed lines"
    body = "Sonar reports these open issues on lines this run changed:\n\n" + "\n".join(lines) + "\n"
    return GateResult(gate="sonar", passed=False, summary=summary, feedback_md=f"## Sonar\n\n{body}")


def find_suppressions(ctx: GateContext, patterns: Sequence[tuple[str, str]]) -> list[tuple[str, int, str]]:
    """Changed lines that silence Sonar: suppression markers in code, Sonar settings in build files. They would make
    the gate pass without fixing anything, so they fail it."""
    if not patterns:
        return []
    found: list[tuple[str, int, str]] = []
    for path, numbers in sorted(ctx.workspace.changed_lines(ctx.base_sha).items()):
        rules = [re.compile(rx) for glob, rx in patterns if glob_match(path, glob)]
        file = ctx.workspace.root / path
        if not rules or file.is_symlink() or not file.is_file():
            continue
        lines = file.read_bytes().decode("utf-8", "replace").splitlines()
        for number in sorted(numbers):
            text = lines[number - 1] if 0 < number <= len(lines) else ""
            if any(rule.search(text) for rule in rules):
                found.append((path, number, text.strip()[:200]))
    return found


def suppression_verdict(found: Sequence[tuple[str, int, str]]) -> GateResult:
    summary = f"sonar: {len(found)} suppression(s) or Sonar setting(s) on changed lines"
    lines = [f"- {path}:{number}: {text}" for path, number, text in found[:MAX_FEEDBACK_ITEMS]]
    if len(found) > MAX_FEEDBACK_ITEMS:
        lines.append(f"... and {len(found) - MAX_FEEDBACK_ITEMS} more")
    body = (
        "These changed lines suppress Sonar issues or change Sonar settings. Remove them and fix the underlying "
        "issues instead:\n\n" + "\n".join(lines) + "\n"
    )
    return GateResult(gate="sonar", passed=False, summary=summary, feedback_md=f"## Sonar\n\n{body}")


def hotspots_md(hotspots: Sequence[SonarHotspot]) -> str:
    lines = [f"- {_where(h.path, h.line)}: {h.message} [{h.rule}]" for h in hotspots]
    intro = "Review these at the pre-PR approval; they do not fail the Sonar gate.\n\n"
    return "# Security hotspots on changed lines\n\n" + intro + "\n".join(lines) + "\n"


@contextmanager
def repo_lock(path: Path, *, timeout_s: float, poll_s: float = 1.0) -> Iterator[None]:
    """One Sonar scan at a time per repository (architecture §5.1): an exclusive `flock` on a file in the
    repository's cache directory, held from the scan until its issues are read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SonarError(f"sonar lock busy after {timeout_s:g}s") from None
                time.sleep(poll_s)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _remove_scan_outputs(root: Path, names: Sequence[str]) -> None:
    """The scanner's working directories in the repository root; `add -A` would stage them otherwise."""
    for name in names:
        path = root / name
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)


def run_sonar_gate(
    ctx: GateContext,
    scan: SonarScan,
    api: SonarClient,
    *,
    project_key: str,
    branch: str | None,
    task_timeout_s: float,
    lock_path: Path,
    lock_timeout_s: float,
    on_hotspots: Callable[[str], object],
    on_warning: Callable[[str], None],
) -> GateResult:
    """Scan, wait for the server's analysis, read open issues and judge those on the run's changed lines.

    New suppressions on changed lines fail the gate before any scan. A scan that fails or leaves no `report-task.txt`
    is a gate failure (feedback for Implement). The server being down, rejecting the token (checked before the scan)
    or failing to answer raises `SonarError`: a stage error, not feedback."""

    def verdict(gate_ctx: GateContext, result: CommandResult, reports: list[Path], refs: tuple[str, ...]) -> GateResult:
        if result.exit_code != 0:
            return _fail(
                "sonar", f"sonar scan failed (exit code {result.exit_code})", "Sonar", _output_section(result), refs
            )
        if not reports:
            return _fail("sonar", "no report-task.txt found", "Sonar", _output_section(result), refs)
        task_id = parse_report_task(reports[0])
        api.wait_for_task(task_id, timeout_s=task_timeout_s, project_key=project_key)
        issues, total = api.open_issues(project_key, branch)
        status, new_coverage = api.quality_gate(project_key, branch)
        changed = gate_ctx.workspace.changed_lines(gate_ctx.base_sha)
        added = {c.path for c in gate_ctx.workspace.changed_paths(gate_ctx.base_sha) if c.status == "A"}
        hotspots = api.hotspots(project_key, branch)
        if hotspots is None:
            on_warning("sonar: hotspots not readable with this token (HTTP 403); none listed for the approval")
        elif kept_hotspots := hotspots_on_changed_lines(hotspots, changed):
            on_hotspots(hotspots_md(kept_hotspots))
        if new_coverage is not None and gate_ctx.threshold * 100 < new_coverage:
            on_warning(
                f"coverage.threshold {gate_ctx.threshold * 100:g}% is below the Sonar quality gate's "
                f"new_coverage {new_coverage:g}%: Sonar may fail coverage that the coverage gate passed"
            )
        return replace(sonar_verdict(issues_on_changed_lines(issues, changed, added), total, status), report_refs=refs)

    if suppressions := find_suppressions(ctx, scan.suppressions):
        return suppression_verdict(suppressions)
    with repo_lock(lock_path, timeout_s=lock_timeout_s):
        api.preflight()
        try:
            return run_gate_command("sonar", "Sonar", replace(ctx, spec=scan.gate), verdict)
        finally:
            _remove_scan_outputs(ctx.workspace.root, scan.scan_outputs)
