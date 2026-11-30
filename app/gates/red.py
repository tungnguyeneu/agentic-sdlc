"""Red gate (architecture §3, stage 2): every new test fails, and only for the reason the stack allows.

Plain code. A baseline run on the checkpoint before the test writer records every test and its outcome; afterwards
the same build command runs again. New tests are the ids the baseline did not have. The gate fails when:
- there are no new tests;
- an existing test that passed in the baseline now fails;
- a new test fails with an exception type outside the pack's list (a compile-time stub mistake, an NPE, ...);
- a new test passes (a stub holds real logic) or is skipped.
"""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.gates.base import GateResult
from app.gates.gates import GateContext, _fail, _output_section, run_gate_command
from app.gates.process import CommandResult
from app.gates.reports.junit import TestSummary, parse_junit, test_outcomes

TITLE = "Red tests"
MAX_LISTED = 50


def _section(title: str, lines: Sequence[str]) -> str:
    shown = list(lines[:MAX_LISTED])
    if len(lines) > MAX_LISTED:
        shown.append(f"... and {len(lines) - MAX_LISTED} more")
    return f"{title}:\n\n" + "\n".join(shown) + "\n"


def red_verdict(
    baseline: Mapping[str, str],
    summary: TestSummary,
    outcomes: Mapping[str, str],
    allowed_types: Sequence[str],
) -> GateResult:
    new = sorted(k for k in outcomes if k not in baseline)
    failures = {f"{f.classname}.{f.name}": f for f in summary.failed}
    broken = sorted(k for k, v in outcomes.items() if baseline.get(k) == "passed" and v == "failed")
    unexpected = [k for k in new if k in failures and failures[k].type not in allowed_types]
    passing = [k for k in new if outcomes[k] == "passed"]
    skipped = [k for k in new if outcomes[k] == "skipped"]

    problems: list[tuple[str, str]] = []  # (summary, feedback section); the first one names the gate failure
    if not new:
        problems.append(
            ("red: no new tests", "No new tests were found. Write a test for every acceptance criterion.\n")
        )
    if broken:
        lines = [f"- {k}: {failures[k].type}: {failures[k].message}" if k in failures else f"- {k}" for k in broken]
        problems.append(
            (f"red: {len(broken)} existing test(s) now fail", _section("Existing tests now failing", lines))
        )
    if unexpected:
        lines = [f"- {k}: {failures[k].type or failures[k].kind}: {failures[k].message}" for k in unexpected]
        allowed = ", ".join(allowed_types)
        problems.append(
            (
                f"red: {len(unexpected)} new test(s) fail with an unexpected exception",
                _section(f"New tests must fail only with: {allowed}. These failed otherwise", lines),
            )
        )
    if passing:
        problems.append(
            (
                f"red: {len(passing)} new test(s) pass before implementation",
                _section(
                    "New tests passing before implementation (a stub holds logic, or the test checks nothing)",
                    [f"- {k}" for k in passing],
                ),
            )
        )
    if skipped:
        problems.append(
            (f"red: {len(skipped)} new test(s) skipped", _section("New tests skipped", [f"- {k}" for k in skipped]))
        )
    if problems:
        body = "\n".join(section for _, section in problems)
        return _fail("red", problems[0][0], TITLE, body)
    return GateResult(gate="red", passed=True, summary=f"red: {len(new)} new test(s) failing as expected")


def run_red_gate(ctx: GateContext, baseline: Mapping[str, str], allowed_types: Sequence[str]) -> GateResult:
    def verdict(ctx: GateContext, result: CommandResult, reports: list[Path], refs: tuple[str, ...]) -> GateResult:
        if not reports:
            summary = f"no test reports found (exit code {result.exit_code})"
            return _fail("red", summary, TITLE, _output_section(result), refs)
        outcome = red_verdict(baseline, parse_junit(reports), test_outcomes(reports), allowed_types)
        return GateResult(
            gate="red",
            passed=outcome.passed,
            summary=outcome.summary,
            feedback_md=outcome.feedback_md,
            report_refs=refs,
        )

    return run_gate_command("red", TITLE, ctx, verdict)


def red_baseline(ctx: GateContext, sha: str) -> dict[str, str]:
    """Test outcomes on checkpoint `sha`, cached in `<state>/red-baseline-<sha>.json` (restartable, no hidden state).
    A baseline without reports (no tests yet, or the build fails) is empty."""
    cache = ctx.state_dir / f"red-baseline-{sha}.json"
    if cache.is_file():
        cached: dict[str, str] = json.loads(cache.read_text())
        return cached
    found: dict[str, str] = {}

    def verdict(ctx: GateContext, result: CommandResult, reports: list[Path], refs: tuple[str, ...]) -> GateResult:
        found.update(test_outcomes(reports))
        return GateResult(gate="red-baseline", passed=True, summary="baseline")

    run_gate_command("red-baseline", TITLE, ctx, verdict)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(found, sort_keys=True))
    return found
