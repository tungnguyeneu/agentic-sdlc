import shlex
from pathlib import Path

import pytest

from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.gates import GateContext, run_build_gate, run_coverage_gate, run_style_gate
from sdlc_worker.gates.process import build_env
from sdlc_worker.stacks.base import GateSpec
from sdlc_worker.workspace.git import GitWorkspace
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote

FIXTURES = Path(__file__).parent.parent / "fixtures"
JUNIT_DIR = "build/test-results/test"
JUNIT = (f"{JUNIT_DIR}/*.xml",)
STYLE = ("build/reports/checkstyle/*.xml",)
JACOCO = ("build/reports/jacoco/test/jacocoTestReport.xml",)


@pytest.fixture
def ws(tmp_path: Path) -> GitWorkspace:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    workspace = GitWorkspace(tmp_path / "repo", tmp_path / "state", author_name="b", author_email="b@localhost")
    workspace.clone(url, "main")
    (workspace.root / "gradlew").write_text("#!/bin/sh\n")
    return workspace


def _ctx(
    ws: GitWorkspace,
    script: str,
    reports: tuple[str, ...],
    *,
    timeout_s: float = 30,
    wrapper: str = "gradlew",
    branches: bool = False,
) -> GateContext:
    state = ws.root.parent / "state"
    return GateContext(
        workspace=ws,
        state_dir=state,
        base_sha=ws.head(),
        env=build_env(home=state, java_home=None, extra={}),
        spec=GateSpec(argv=("sh", "-c", script), reports=reports, timeout_s=timeout_s),
        wrapper=wrapper,
        source_roots=("src/main/java",),
        threshold=0.9,
        attempt=1,
        branches=branches,
    )


def _copy(fixture: str, dest: str) -> str:
    source, parent = shlex.quote(str(FIXTURES / fixture)), shlex.quote(str(Path(dest).parent))
    return f"mkdir -p {parent} && cp {source} {shlex.quote(dest)}"


def test_build_gate_green(ws: GitWorkspace) -> None:
    result = run_build_gate(_ctx(ws, _copy("junit/passing.xml", f"{JUNIT_DIR}/TEST-a.xml"), JUNIT))
    assert (result.gate, result.passed, result.summary) == ("build", True, "tests: 3 run, 0 failed")
    assert result.feedback_md == ""


def test_build_gate_failing_tests(ws: GitWorkspace) -> None:
    result = run_build_gate(_ctx(ws, _copy("junit/failing.xml", f"{JUNIT_DIR}/TEST-a.xml") + "; exit 1", JUNIT))
    assert (result.passed, result.summary) == (False, "tests: 2 run, 1 failed")
    assert result.feedback_md.startswith("## Build and tests\n")
    assert "- com.example.GreetingServiceTest.greets (failure): expected: <Hello, Bob!>" in result.feedback_md


def test_build_gate_no_reports_shows_output(ws: GitWorkspace) -> None:
    result = run_build_gate(_ctx(ws, "echo 'error: cannot find symbol'; exit 1", JUNIT))
    assert not result.passed
    assert "no test reports found" in result.summary
    assert "```\n" in result.feedback_md
    block = result.feedback_md.split("```")[1]
    assert "error: cannot find symbol" in block


def test_build_gate_exit0_without_reports_fails(ws: GitWorkspace) -> None:
    result = run_build_gate(_ctx(ws, "exit 0", JUNIT))
    assert not result.passed
    assert "no test reports found" in result.summary


def test_stale_reports_are_removed_before_running(ws: GitWorkspace) -> None:
    stale = ws.root / JUNIT_DIR / "TEST-a.xml"
    stale.parent.mkdir(parents=True)
    stale.write_text((FIXTURES / "junit" / "passing.xml").read_text())
    result = run_build_gate(_ctx(ws, "exit 1", JUNIT))
    assert not result.passed
    assert not stale.exists()


def test_too_many_report_files(ws: GitWorkspace) -> None:
    script = f"mkdir -p {JUNIT_DIR} && cd {JUNIT_DIR} && for i in $(seq 1 5001); do : > r$i.xml; done"
    result = run_build_gate(_ctx(ws, script, JUNIT))
    assert not result.passed
    assert result.summary == "report rejected: too many report files"


def test_report_rejected(ws: GitWorkspace) -> None:
    result = run_build_gate(_ctx(ws, _copy("xml/billion_laughs.xml", f"{JUNIT_DIR}/TEST-a.xml"), JUNIT))
    assert not result.passed
    assert result.summary.startswith("report rejected: ")


def test_symlinked_report_is_ignored(ws: GitWorkspace) -> None:
    target = ws.root.parent / "outside.xml"
    target.write_text((FIXTURES / "junit" / "passing.xml").read_text())
    script = f"mkdir -p {JUNIT_DIR} && ln -s {shlex.quote(str(target))} {JUNIT_DIR}/TEST-a.xml"
    result = run_build_gate(_ctx(ws, script, JUNIT))
    assert not result.passed
    assert "no test reports found" in result.summary


def test_wrapper_missing(ws: GitWorkspace) -> None:
    (ws.root / "gradlew").unlink()
    result = run_build_gate(_ctx(ws, "touch ran", JUNIT))
    assert (result.passed, result.summary) == (False, "build wrapper missing: gradlew")
    assert not (ws.root / "ran").exists()


def test_style_gate_violations_even_on_nonzero_exit(ws: GitWorkspace) -> None:
    report = ws.root / "build/reports/checkstyle/main.xml"
    text = (FIXTURES / "checkstyle" / "violations.xml").read_text().replace("@REPO@", str(ws.root))
    script = f"mkdir -p build/reports/checkstyle && printf '%s' {shlex.quote(text)} > {report}; exit 1"
    result = run_style_gate(_ctx(ws, script, STYLE))
    assert (result.gate, result.passed, result.summary) == ("style", False, "style: 1 violation(s)")
    assert result.feedback_md.startswith("## Style (Checkstyle)\n")
    assert (
        "- src/main/java/com/example/App.java:3: Using the '.*' form of import should be avoided - java.util.*."
        " [AvoidStarImport]" in result.feedback_md
    )


def test_style_gate_clean(ws: GitWorkspace) -> None:
    result = run_style_gate(_ctx(ws, _copy("checkstyle/clean.xml", "build/reports/checkstyle/main.xml"), STYLE))
    assert (result.passed, result.summary) == (True, "style: 0 violation(s)")


def test_style_gate_many_violations_truncated(ws: GitWorkspace) -> None:
    errors = "".join(
        f'<error line="{i}" severity="error" message="m{i}" source="x.LineLengthCheck"/>' for i in range(1, 251)
    )
    text = f'<checkstyle><file name="{ws.root}/src/main/java/A.java">{errors}</file></checkstyle>'
    script = f"mkdir -p build/reports/checkstyle && printf '%s' {shlex.quote(text)} > build/reports/checkstyle/main.xml"
    result = run_style_gate(_ctx(ws, script, STYLE))
    assert result.summary == "style: 250 violation(s)"
    assert "- src/main/java/A.java:200: m200 [LineLength]" in result.feedback_md
    assert "A.java:201:" not in result.feedback_md
    assert "... and 50 more" in result.feedback_md


def _jacoco(lines: dict[int, bool]) -> str:
    rows = "".join(
        f'<line nr="{n}" mi="{0 if c else 1}" ci="{1 if c else 0}" mb="0" cb="0"/>' for n, c in lines.items()
    )
    source = f'<sourcefile name="App.java">{rows}</sourcefile>'
    return f'<report name="s"><package name="com/example">{source}</package></report>'


def _write_jacoco(lines: dict[int, bool]) -> str:
    path = JACOCO[0]
    return f"mkdir -p {shlex.quote(str(Path(path).parent))} && printf '%s' {shlex.quote(_jacoco(lines))} > {path}"


def test_coverage_gate_below_threshold(ws: GitWorkspace) -> None:
    ctx = _ctx(ws, _write_jacoco({3: True, 4: True, 5: False, 6: False}), JACOCO)
    app = ws.root / "src/main/java/com/example/App.java"
    app.write_text(app.read_text() + "// a\n// b\n// c\n")
    ws.stage_all()
    ws.commit_checkpoint("implement")
    result = run_coverage_gate(ctx)
    assert (result.gate, result.passed) == ("coverage", False)
    assert result.summary == "coverage: 33.3% of 3 changed lines (threshold 90%)"
    assert result.feedback_md.startswith("## Coverage\n")
    assert "diff coverage 33.3% < 90%" in result.feedback_md
    assert "- src/main/java/com/example/App.java: lines 5, 6" in result.feedback_md


def test_coverage_gate_passes_without_executable_changes(ws: GitWorkspace) -> None:
    result = run_coverage_gate(_ctx(ws, _write_jacoco({3: False}), JACOCO))
    assert (result.passed, result.summary) == (True, "coverage: 100.0% of 0 changed lines (threshold 90%)")


def test_coverage_gate_without_report_fails(ws: GitWorkspace) -> None:
    result = run_coverage_gate(_ctx(ws, "exit 0", JACOCO))
    assert not result.passed
    assert "no coverage report found" in result.summary


def test_timeout_reported(ws: GitWorkspace) -> None:
    result = run_build_gate(_ctx(ws, "sleep 5", JUNIT, timeout_s=1))
    assert (result.passed, result.summary) == (False, "timed out after 1s")


def test_log_written_per_attempt(ws: GitWorkspace) -> None:
    run_build_gate(_ctx(ws, "echo hello", JUNIT))
    assert "hello" in (ws.root.parent / "state" / "logs" / "build-1.log").read_text()


def test_result_type(ws: GitWorkspace) -> None:
    assert isinstance(run_style_gate(_ctx(ws, "exit 0", STYLE)), GateResult)


def test_coverage_gate_feedback_names_missed_branches(ws: GitWorkspace) -> None:
    row = '<line nr="4" mi="0" ci="2" mb="1" cb="1"/>'
    source = f'<sourcefile name="App.java">{row}</sourcefile>'
    xml = f'<report name="s"><package name="com/example">{source}</package></report>'
    path = JACOCO[0]
    script = f"mkdir -p {shlex.quote(str(Path(path).parent))} && printf '%s' {shlex.quote(xml)} > {path}"
    ctx = _ctx(ws, script, JACOCO, branches=True)
    app = ws.root / "src/main/java/com/example/App.java"
    app.write_text(app.read_text() + "// a\n")
    ws.stage_all()
    ws.commit_checkpoint("implement")
    result = run_coverage_gate(ctx)
    assert (result.passed, result.summary) == (
        False,
        "coverage: 66.7% of 1 changed lines and 2 branches (threshold 90%)",
    )
    assert "Changed lines with missed branches:" in result.feedback_md
    assert "- src/main/java/com/example/App.java: line 4 (1 of 2 branches)" in result.feedback_md
