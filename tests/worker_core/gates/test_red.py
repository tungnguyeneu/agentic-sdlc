import json
import stat
from dataclasses import replace
from pathlib import Path

from sdlc_worker.gates.gates import GateContext
from sdlc_worker.gates.process import build_env
from sdlc_worker.gates.red import red_baseline, red_verdict, run_red_gate
from sdlc_worker.gates.reports.junit import FailedTest, TestSummary, parse_junit, test_outcomes
from sdlc_worker.stacks.base import GateSpec
from tests.worker_core.worker.fakes import FakeWorkspace

FIXTURES = Path(__file__).parent.parent / "fixtures"
ALLOWED = ("org.opentest4j.AssertionFailedError", "java.lang.UnsupportedOperationException")
ASSERTION = "org.opentest4j.AssertionFailedError"
UOE = "java.lang.UnsupportedOperationException"


def _summary(*failed: FailedTest) -> TestSummary:
    return TestSummary(tests=0, failures=len(failed), errors=0, skipped=0, failed=tuple(failed))


def _fail(name: str, type_: str, classname: str = "com.example.NewTest") -> FailedTest:
    return FailedTest(classname, name, "failure", "boom", type_)


BASE = {"com.example.OldTest.works": "passed"}


def test_red_verdict_passes_assertion_and_uoe() -> None:
    outcomes = {**BASE, "com.example.NewTest.a": "failed", "com.example.NewTest.b": "failed"}
    result = red_verdict(BASE, _summary(_fail("a", ASSERTION), _fail("b", UOE)), outcomes, ALLOWED)
    assert (result.passed, result.summary, result.gate) == (True, "red: 2 new test(s) failing as expected", "red")


def test_red_verdict_new_test_passes() -> None:
    outcomes = {**BASE, "com.example.NewTest.a": "failed", "com.example.NewTest.b": "passed"}
    result = red_verdict(BASE, _summary(_fail("a", UOE)), outcomes, ALLOWED)
    assert (result.passed, result.summary) == (False, "red: 1 new test(s) pass before implementation")
    assert "- com.example.NewTest.b" in result.feedback_md


def test_red_verdict_unexpected_exception() -> None:
    outcomes = {**BASE, "com.example.NewTest.a": "failed"}
    result = red_verdict(BASE, _summary(_fail("a", "java.lang.NullPointerException")), outcomes, ALLOWED)
    assert (result.passed, result.summary) == (False, "red: 1 new test(s) fail with an unexpected exception")
    assert "- com.example.NewTest.a: java.lang.NullPointerException: boom" in result.feedback_md


def test_red_verdict_existing_test_broken() -> None:
    outcomes = {"com.example.OldTest.works": "failed", "com.example.NewTest.a": "failed"}
    broken = _fail("works", ASSERTION, classname="com.example.OldTest")
    result = red_verdict(BASE, _summary(broken, _fail("a", UOE)), outcomes, ALLOWED)
    assert (result.passed, result.summary) == (False, "red: 1 existing test(s) now fail")
    assert "com.example.OldTest.works" in result.feedback_md


def test_red_verdict_preexisting_failure_is_not_blamed() -> None:
    base = {"com.example.OldTest.flaky": "failed"}
    outcomes = {**base, "com.example.NewTest.a": "failed"}
    old = _fail("flaky", "java.lang.IllegalStateException", classname="com.example.OldTest")
    assert red_verdict(base, _summary(old, _fail("a", UOE)), outcomes, ALLOWED).passed


def test_red_verdict_no_new_tests() -> None:
    result = red_verdict(BASE, _summary(), dict(BASE), ALLOWED)
    assert (result.passed, result.summary) == (False, "red: no new tests")


def test_red_verdict_skipped_new_test() -> None:
    outcomes = {**BASE, "com.example.NewTest.a": "failed", "com.example.NewTest.b": "skipped"}
    result = red_verdict(BASE, _summary(_fail("a", UOE)), outcomes, ALLOWED)
    assert (result.passed, result.summary) == (False, "red: 1 new test(s) skipped")


def test_red_verdict_parameterized_names() -> None:
    first, second = "greets(String)[1]", "greets(String)[2]"
    outcomes = {**BASE, f"com.example.NewTest.{first}": "failed", f"com.example.NewTest.{second}": "passed"}
    result = red_verdict(BASE, _summary(_fail(first, ASSERTION)), outcomes, ALLOWED)
    assert result.summary == "red: 1 new test(s) pass before implementation"
    assert f"com.example.NewTest.{second}" in result.feedback_md
    assert f"com.example.NewTest.{first}\n" not in result.feedback_md


def test_junit_failure_type_parsed() -> None:
    summary = parse_junit([FIXTURES / "junit" / "failing.xml"])
    assert summary.failed[0].type == "org.opentest4j.AssertionFailedError"
    outcomes = test_outcomes([FIXTURES / "junit" / "failing.xml", FIXTURES / "junit" / "skipped.xml"])
    assert outcomes["com.example.GreetingServiceTest.greets"] == "failed"
    assert outcomes["com.example.GreetingServiceTest.greetsBlank"] == "passed"
    assert "skipped" in outcomes.values()


FAKE = """#!/bin/sh
echo run >> "$HOME/runs"
mkdir -p build/test-results/test
cat > build/test-results/test/TEST-x.xml <<'XML'
@REPORT@
XML
exit @EXIT@
"""


def _gate_ctx(tmp_path: Path, report: str | None, exit_code: int = 0) -> GateContext:
    workspace = FakeWorkspace(tmp_path / "repo")
    workspace.root.mkdir(parents=True, exist_ok=True)
    script = FAKE.replace("@EXIT@", str(exit_code))
    if report is None:
        script = f'#!/bin/sh\necho run >> "$HOME/runs"\necho compile error\nexit {exit_code}\n'
    else:
        script = script.replace("@REPORT@", report)
    wrapper = workspace.root / "gradlew"
    wrapper.write_text(script)
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return GateContext(
        workspace=workspace,
        state_dir=state,
        base_sha="0" * 40,
        env=build_env(home=state, java_home=None, extra={}),
        spec=GateSpec(argv=("./gradlew", "test"), reports=("build/test-results/test/*.xml",), timeout_s=30),
        wrapper="gradlew",
        source_roots=("src/main/java",),
        threshold=0.9,
        attempt=1,
    )


def test_red_baseline_cached(tmp_path: Path) -> None:
    ctx = _gate_ctx(tmp_path, '<testsuite><testcase classname="A" name="ok"/></testsuite>')
    assert red_baseline(ctx, "abc") == {"A.ok": "passed"}
    assert red_baseline(ctx, "abc") == {"A.ok": "passed"}
    assert (tmp_path / "state" / "runs").read_text().count("run") == 1
    assert json.loads((tmp_path / "state" / "red-baseline-abc.json").read_text()) == {"A.ok": "passed"}


def test_run_red_gate_no_reports(tmp_path: Path) -> None:
    ctx = _gate_ctx(tmp_path, None, exit_code=1)
    result = run_red_gate(ctx, {}, ALLOWED)
    assert (result.passed, result.gate) == (False, "red")
    assert result.summary == "no test reports found (exit code 1)"
    assert "compile error" in result.feedback_md


def test_run_red_gate_end_to_end(tmp_path: Path) -> None:
    report = (
        '<testsuite><testcase classname="A" name="ok"/>'
        f'<testcase classname="N" name="t"><failure message="nope" type="{UOE}"/></testcase></testsuite>'
    )
    result = run_red_gate(_gate_ctx(tmp_path, report, exit_code=1), {"A.ok": "passed"}, ALLOWED)
    assert (result.passed, result.summary) == (True, "red: 1 new test(s) failing as expected")


def test_failed_baseline_is_not_cached(tmp_path: Path) -> None:
    """A baseline that timed out or broke must not be cached as "no tests": every existing test would become new."""
    import pytest

    from sdlc_worker.gates.red import BaselineError

    slow = _gate_ctx(tmp_path / "slow", None)
    (slow.workspace.root / "gradlew").write_text("#!/bin/sh\nsleep 5\n")
    slow = replace(slow, spec=replace(slow.spec, timeout_s=0.5))
    with pytest.raises(BaselineError, match="timed out"):
        red_baseline(slow, "abc")
    assert not (slow.state_dir / "red-baseline-abc.json").exists()

    broken = _gate_ctx(tmp_path / "broken", None, exit_code=1)
    with pytest.raises(BaselineError, match="no test reports found"):
        red_baseline(broken, "abc")
    assert not (broken.state_dir / "red-baseline-abc.json").exists()


def test_baseline_without_tests_is_empty(tmp_path: Path) -> None:
    ctx = _gate_ctx(tmp_path, None, exit_code=0)
    assert red_baseline(ctx, "abc") == {}
    assert (ctx.state_dir / "red-baseline-abc.json").read_text() == "{}"


def test_red_verdict_existing_test_removed_or_skipped() -> None:
    """The test writer may edit src/test: deleting or disabling a passing test silently shrinks the safety net."""
    base = {"com.example.OldTest.works": "passed", "com.example.OldTest.also": "passed"}
    outcomes = {"com.example.OldTest.also": "skipped", "com.example.NewTest.a": "failed"}
    result = red_verdict(base, _summary(_fail("a", UOE)), outcomes, ALLOWED)
    assert (result.passed, result.summary) == (False, "red: 2 existing test(s) removed or skipped")
    assert "- com.example.OldTest.works (removed)" in result.feedback_md
    assert "- com.example.OldTest.also (skipped)" in result.feedback_md
