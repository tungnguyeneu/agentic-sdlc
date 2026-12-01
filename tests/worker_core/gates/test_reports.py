from pathlib import Path

import pytest

from sdlc_worker.gates.reports import xmlsafe
from sdlc_worker.gates.reports.checkstyle import Violation, parse_checkstyle
from sdlc_worker.gates.reports.jacoco import JacocoLine, parse_jacoco
from sdlc_worker.gates.reports.junit import FailedTest, TestSummary, parse_junit
from sdlc_worker.gates.reports.xmlsafe import MAX_REPORT_BYTES, ReportRejected, parse_xml

FIXTURES = Path(__file__).parent.parent / "fixtures"


def test_junit_passing() -> None:
    assert parse_junit([FIXTURES / "junit" / "passing.xml"]) == TestSummary(3, 0, 0, 0, ())


def test_junit_failure_and_error() -> None:
    summary = parse_junit([FIXTURES / "junit" / "failing.xml", FIXTURES / "junit" / "error.xml"])
    assert (summary.tests, summary.failures, summary.errors) == (3, 1, 1)
    assert summary.failed[0] == FailedTest(
        "com.example.GreetingServiceTest",
        "greets",
        "failure",
        "expected: <Hello, Bob!> but was: <Hi, Bob!>",
        "org.opentest4j.AssertionFailedError",
    )
    assert summary.failed[1] == FailedTest(
        "com.example.GreetingControllerTest",
        "returnsGreeting",
        "error",
        "Failed to load ApplicationContext",
        "java.lang.IllegalStateException",
    )


def test_junit_testsuites_root(tmp_path: Path) -> None:
    report = tmp_path / "all.xml"
    report.write_text(
        "<testsuites>"
        '<testsuite name="a" tests="2"><testcase classname="A" name="x"/><testcase classname="A" name="y"/></testsuite>'
        '<testsuite name="b" tests="1"><testcase classname="B" name="z"><failure message="boom"/></testcase>'
        "</testsuite></testsuites>"
    )
    summary = parse_junit([report])
    assert (summary.tests, summary.failures) == (3, 1)
    assert summary.failed == (FailedTest("B", "z", "failure", "boom"),)


def test_junit_skipped() -> None:
    summary = parse_junit([FIXTURES / "junit" / "skipped.xml"])
    assert (summary.tests, summary.skipped, summary.failures, summary.failed) == (2, 1, 0, ())


def test_junit_message_is_truncated(tmp_path: Path) -> None:
    report = tmp_path / "long.xml"
    report.write_text(
        f'<testsuite><testcase classname="A" name="x"><failure message="{"m" * 5000}"/></testcase></testsuite>'
    )
    assert len(parse_junit([report]).failed[0].message) == 2000


def test_checkstyle_violations(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    report = tmp_path / "main.xml"
    report.write_text((FIXTURES / "checkstyle" / "violations.xml").read_text().replace("@REPO@", str(repo)))
    assert parse_checkstyle([report], repo) == [
        Violation(
            file="src/main/java/com/example/App.java",
            line=3,
            column=8,
            severity="error",
            message="Using the '.*' form of import should be avoided - java.util.*.",
            source="com.puppycrawl.tools.checkstyle.checks.imports.AvoidStarImportCheck",
        )
    ]


def test_checkstyle_file_outside_repo_kept_absolute(tmp_path: Path) -> None:
    report = tmp_path / "main.xml"
    report.write_text((FIXTURES / "checkstyle" / "violations.xml").read_text().replace("@REPO@", "/elsewhere"))
    assert parse_checkstyle([report], tmp_path / "repo")[0].file == "/elsewhere/src/main/java/com/example/App.java"


def test_checkstyle_clean() -> None:
    assert parse_checkstyle([FIXTURES / "checkstyle" / "clean.xml"], Path("/work/repo")) == []


def test_jacoco_lines() -> None:
    assert parse_jacoco(FIXTURES / "jacoco" / "report.xml") == {
        "com/example/GreetingService.java": {
            3: JacocoLine(True),
            5: JacocoLine(True, branches=2, covered_branches=2),
            9: JacocoLine(False),
        },
        "com/example/sub/Util.java": {4: JacocoLine(True)},
    }


def test_jacoco_with_doctype(tmp_path: Path) -> None:
    """Real JaCoCo reports declare a DTD by public id; the declaration is allowed, entities are not."""
    report = tmp_path / "jacoco.xml"
    body = (FIXTURES / "jacoco" / "report.xml").read_text().split("\n", 1)[1]
    header = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    report.write_text(f'{header}<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">{body}')
    assert parse_jacoco(report)["com/example/sub/Util.java"] == {4: JacocoLine(True)}


def test_rejects_entity_expansion() -> None:
    with pytest.raises(ReportRejected):
        parse_junit([FIXTURES / "xml" / "billion_laughs.xml"])


def test_rejects_external_entity() -> None:
    with pytest.raises(ReportRejected):
        parse_junit([FIXTURES / "xml" / "external_entity.xml"])


def test_rejects_oversized_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = tmp_path / "big.xml"
    with report.open("wb") as fh:
        fh.truncate(MAX_REPORT_BYTES + 1024 * 1024)

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("parser must not run on an oversized report")

    monkeypatch.setattr(xmlsafe.DefusedET, "parse", never)
    with pytest.raises(ReportRejected, match="too large"):
        parse_xml(report)


def test_rejects_malformed(tmp_path: Path) -> None:
    report = tmp_path / "bad.xml"
    report.write_text("<testsuite")
    with pytest.raises(ReportRejected):
        parse_junit([report])


def test_parse_jacoco_reads_branches(tmp_path: Path) -> None:
    report = tmp_path / "jacoco.xml"
    report.write_text(
        '<report name="s"><package name="p"><sourcefile name="A.java">'
        '<line nr="7" mi="0" ci="3" mb="1" cb="1"/><line nr="8" mi="1" ci="0"/>'
        "</sourcefile></package></report>"
    )
    assert parse_jacoco(report)["p/A.java"] == {7: JacocoLine(True, 2, 1), 8: JacocoLine(False, 0, 0)}


def test_parse_jacoco_rejects_bad_branch_count(tmp_path: Path) -> None:
    report = tmp_path / "jacoco.xml"
    report.write_text(
        '<report name="s"><package name="p"><sourcefile name="A.java"><line nr="7" ci="1" mb="x"/>'
        "</sourcefile></package></report>"
    )
    with pytest.raises(ReportRejected):
        parse_jacoco(report)
