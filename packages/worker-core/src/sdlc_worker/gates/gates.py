"""Build/tests, style and coverage gates (architecture §5). Plain code: run the pack's command, parse its reports.

Each gate deletes its own reports before running, so a stale report can never turn it green, and fails when the
reports it needs are missing.
"""

import os
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.diffcov import diff_coverage
from sdlc_worker.gates.process import CommandResult, run_command
from sdlc_worker.gates.reports.checkstyle import Violation, parse_checkstyle
from sdlc_worker.gates.reports.jacoco import JacocoLine, parse_jacoco
from sdlc_worker.gates.reports.junit import parse_junit
from sdlc_worker.gates.reports.xmlsafe import MAX_REPORT_FILES, ReportRejected
from sdlc_worker.stacks.base import GateSpec
from sdlc_worker.workspace.base import Workspace

MAX_FEEDBACK_ITEMS = 200


@dataclass(frozen=True)
class GateContext:
    workspace: Workspace
    state_dir: Path
    base_sha: str  # the run base: the base-branch commit cloned at setup
    env: Mapping[str, str]
    spec: GateSpec
    wrapper: str
    source_roots: tuple[str, ...]
    threshold: float
    attempt: int
    branches: bool = False  # count JaCoCo branches as Sonar does (coverage.branches)


class _TooManyReports(Exception):
    pass


def _inside(path: Path, root: str) -> bool:
    return os.path.realpath(path).startswith(root + os.sep)


def _report_files(ctx: GateContext) -> Iterator[Path]:
    """Regular files matching the report globs, inside the repository. Symlinks are never followed."""
    root = os.path.realpath(ctx.workspace.root)
    for pattern in ctx.spec.reports:
        for path in sorted(ctx.workspace.root.glob(pattern)):
            if not path.is_symlink() and path.is_file() and _inside(path, root):
                yield path


def _collect(ctx: GateContext) -> list[Path]:
    found: list[Path] = []
    for path in _report_files(ctx):
        found.append(path)
        if len(found) > MAX_REPORT_FILES:
            raise _TooManyReports
    return found


def _delete_reports(ctx: GateContext) -> None:
    root = os.path.realpath(ctx.workspace.root)
    for pattern in ctx.spec.reports:
        for path in ctx.workspace.root.glob(pattern):
            if path.is_symlink() or (path.is_file() and _inside(path, root)):
                path.unlink()


def _fence(text: str) -> str:
    """A fenced block whose fence is longer than any backtick run inside `text`."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}\n"


def _seconds(value: float) -> str:
    return f"{value:g}s"


def _fail(gate: str, summary: str, title: str, body: str, refs: Sequence[str] = ()) -> GateResult:
    return GateResult(
        gate=gate,
        passed=False,
        summary=summary,
        feedback_md=f"## {title}\n\n{body}",
        report_refs=tuple(refs),
    )


Verdict = Callable[[GateContext, CommandResult, list[Path], tuple[str, ...]], GateResult]


def run_gate_command(gate: str, title: str, ctx: GateContext, verdict: Verdict) -> GateResult:
    """Shared steps: wrapper check, stale-report removal, the command, report collection."""
    if not (ctx.workspace.root / ctx.wrapper).is_file():
        summary = f"build wrapper missing: {ctx.wrapper}"
        return _fail(gate, summary, title, f"{summary}\n")
    _delete_reports(ctx)
    log_path = ctx.state_dir / "logs" / f"{gate}-{ctx.attempt}.log"
    try:
        result = run_command(
            ctx.spec.argv, cwd=ctx.workspace.root, env=ctx.env, timeout_s=ctx.spec.timeout_s, log_path=log_path
        )
    except OSError as exc:
        summary = f"cannot run {ctx.spec.argv[0]}: {exc.strerror or exc}"
        return _fail(gate, summary, title, f"{summary}\n")
    refs: tuple[str, ...] = (str(log_path),)
    if result.timed_out:
        summary = f"timed out after {_seconds(ctx.spec.timeout_s)}"
        return _fail(gate, summary, title, f"{summary}. Last output:\n\n{_fence(result.output_tail)}", refs)
    try:
        reports = _collect(ctx)
        refs += tuple(os.path.relpath(p, ctx.workspace.root) for p in reports)
        return verdict(ctx, result, reports, refs)
    except _TooManyReports:
        return _fail(gate, "report rejected: too many report files", title, "too many report files\n", refs)
    except ReportRejected as exc:
        return _fail(gate, f"report rejected: {exc}", title, f"report rejected: {exc}\n", refs)


def _output_section(result: CommandResult) -> str:
    return f"Command exited with code {result.exit_code}. Last output:\n\n{_fence(result.output_tail)}"


def _build_verdict(ctx: GateContext, result: CommandResult, reports: list[Path], refs: tuple[str, ...]) -> GateResult:
    title = "Build and tests"
    if not reports:
        summary = f"no test reports found (exit code {result.exit_code})"
        return _fail("build", summary, title, _output_section(result), refs)
    tests = parse_junit(reports)
    failed = tests.failures + tests.errors
    summary = f"tests: {tests.tests} run, {failed} failed"
    if failed == 0 and result.exit_code == 0:
        return GateResult(gate="build", passed=True, summary=summary, report_refs=refs)
    lines = [f"- {t.classname}.{t.name} ({t.kind}): {t.message}" for t in tests.failed[:MAX_FEEDBACK_ITEMS]]
    if len(tests.failed) > MAX_FEEDBACK_ITEMS:
        lines.append(f"... and {len(tests.failed) - MAX_FEEDBACK_ITEMS} more")
    body = "\n".join(lines) + "\n" if lines else ""
    if result.exit_code != 0:
        body += ("\n" if body else "") + _output_section(result)
    return _fail("build", summary, title, body, refs)


def _short_source(source: str) -> str:
    return source.rsplit(".", 1)[-1].removesuffix("Check")


def _violation_line(v: Violation) -> str:
    return f"- {v.file}:{v.line}: {v.message} [{_short_source(v.source)}]"


def _style_verdict(ctx: GateContext, result: CommandResult, reports: list[Path], refs: tuple[str, ...]) -> GateResult:
    title = "Style (Checkstyle)"
    if not reports:
        summary = f"no style reports found (exit code {result.exit_code})"
        return _fail("style", summary, title, _output_section(result), refs)
    violations = parse_checkstyle(reports, ctx.workspace.root)
    summary = f"style: {len(violations)} violation(s)"
    if violations:
        lines = [_violation_line(v) for v in violations[:MAX_FEEDBACK_ITEMS]]
        if len(violations) > MAX_FEEDBACK_ITEMS:
            lines.append(f"... and {len(violations) - MAX_FEEDBACK_ITEMS} more")
        return _fail("style", summary, title, "\n".join(lines) + "\n", refs)
    if result.exit_code != 0:
        return _fail("style", summary, title, _output_section(result), refs)
    return GateResult(gate="style", passed=True, summary=summary, report_refs=refs)


def _percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def _merge(old: JacocoLine | None, new: JacocoLine) -> JacocoLine:
    """Several reports may list the same line: covered if any ran it, the best branch count."""
    if old is None:
        return new
    best = max(old, new, key=lambda line: (line.covered_branches, line.branches))
    return JacocoLine(old.covered or new.covered, best.branches, best.covered_branches)


def _coverage_verdict(
    ctx: GateContext, result: CommandResult, reports: list[Path], refs: tuple[str, ...]
) -> GateResult:
    title = "Coverage"
    if result.exit_code != 0:
        return _fail(
            "coverage", f"coverage build failed (exit code {result.exit_code})", title, _output_section(result), refs
        )
    if not reports:
        return _fail("coverage", "no coverage report found", title, "no coverage report found\n", refs)
    report: dict[str, dict[int, JacocoLine]] = {}
    for path in reports:
        for key, file_lines in parse_jacoco(path).items():
            merged = report.setdefault(key, {})
            for number, line in file_lines.items():
                merged[number] = _merge(merged.get(number), line)
    changed = ctx.workspace.changed_lines(ctx.base_sha)
    coverage = diff_coverage(changed, report, ctx.source_roots, branches=ctx.branches)
    threshold = f"{ctx.threshold * 100:g}%"
    counted = f"{coverage.executable} changed lines" + (
        f" and {coverage.branches} branches" if coverage.branches else ""
    )
    summary = f"coverage: {_percent(coverage.ratio)} of {counted} (threshold {threshold})"
    if coverage.executable + coverage.branches == 0 or coverage.ratio >= ctx.threshold:
        return GateResult(gate="coverage", passed=True, summary=summary, report_refs=refs)
    lines = [f"diff coverage {_percent(coverage.ratio)} < {threshold}"]
    if coverage.uncovered:
        lines += ["", "Changed lines no test runs:"]
        lines += [f"- {path}: lines {', '.join(map(str, numbers))}" for path, numbers in coverage.uncovered.items()]
    if coverage.missed_branches:
        lines += ["", "Changed lines with missed branches:"]
        for file, missed in coverage.missed_branches.items():
            parts = [f"line {n} ({cb} of {total} branches)" for n, (cb, total) in missed.items()]
            lines.append(f"- {file}: {', '.join(parts)}")
    return _fail("coverage", summary, title, "\n".join(lines) + "\n", refs)


def run_build_gate(ctx: GateContext) -> GateResult:
    return run_gate_command("build", "Build and tests", ctx, _build_verdict)


def run_style_gate(ctx: GateContext) -> GateResult:
    return run_gate_command("style", "Style (Checkstyle)", ctx, _style_verdict)


def run_coverage_gate(ctx: GateContext) -> GateResult:
    return run_gate_command("coverage", "Coverage", ctx, _coverage_verdict)
