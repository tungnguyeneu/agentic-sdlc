"""The Sonar verdict: `report-task.txt`, issues on changed lines, feedback (M5 design decisions 9–11)."""

from pathlib import Path

import pytest

from sdlc_worker.gates.reports.xmlsafe import ReportRejected
from sdlc_worker.gates.sonar import (
    MAX_ISSUES,
    hotspots_md,
    hotspots_on_changed_lines,
    issues_on_changed_lines,
    parse_report_task,
    sonar_verdict,
)
from sdlc_worker.gates.sonar_api import SonarHotspot, SonarIssue

A = "src/main/java/A.java"


def _issue(path: str | None = A, start: int | None = 12, end: int | None = None, key: str = "I1") -> SonarIssue:
    return SonarIssue(key, "java:S1068", "Remove this unused field", path, start, end or start, "LOW")


def test_parse_report_task_reads_id(tmp_path: Path) -> None:
    path = tmp_path / "report-task.txt"
    path.write_text("projectKey=k\nserverUrl=http://127.0.0.1:9000\nceTaskId=AZ-x_1\nceTaskUrl=http://x/api/ce/task\n")
    assert parse_report_task(path) == "AZ-x_1"


def test_parse_report_task_rejects(tmp_path: Path) -> None:
    target = tmp_path / "real.txt"
    target.write_text("ceTaskId=ok\n")
    link = tmp_path / "link.txt"
    link.symlink_to(target)
    big = tmp_path / "big.txt"
    big.write_text("ceTaskId=ok\n" + "x" * (10 * 1024 * 1024))
    missing = tmp_path / "missing.txt"
    missing.write_text("projectKey=k\n")
    hostile = tmp_path / "hostile.txt"
    hostile.write_text("ceTaskId=../x&id=y\n")
    for path in (link, big, missing, hostile):
        with pytest.raises(ReportRejected):
            parse_report_task(path)


def test_report_task_ignores_urls(tmp_path: Path) -> None:
    path = tmp_path / "report-task.txt"
    path.write_text("serverUrl=https://evil\nceTaskUrl=https://evil/api/ce/task?id=T\ndashboardUrl=x\nceTaskId=T9\n")
    assert parse_report_task(path) == "T9"


def test_issue_filter_line_range() -> None:
    spanning = _issue(start=10, end=14)
    assert issues_on_changed_lines([spanning], {A: {12}}, set()) == [spanning]
    assert issues_on_changed_lines([spanning], {A: {20}}, set()) == []


def test_issue_filter_file_level_only_for_added_files() -> None:
    file_level = _issue(start=None)
    assert issues_on_changed_lines([file_level], {A: {1}}, {A}) == [file_level]
    assert issues_on_changed_lines([file_level], {A: {1}}, set()) == []


def test_issue_filter_ignores_unknown_paths() -> None:
    assert issues_on_changed_lines([_issue(path=None), _issue(path="../etc/x")], {A: {12}}, {A}) == []


def test_sonar_verdict_pass_fail_and_cap() -> None:
    passed = sonar_verdict([], 3, "OK")
    assert (passed.gate, passed.passed, passed.summary) == (
        "sonar",
        True,
        "sonar: 0 issue(s) on changed lines (quality gate OK)",
    )
    failed = sonar_verdict([_issue()], 3, "ERROR")
    assert (failed.passed, failed.summary) == (False, "sonar: 1 issue(s) on changed lines")
    assert failed.feedback_md.startswith("## Sonar\n")
    assert f"- {A}:12: Remove this unused field [java:S1068, LOW]" in failed.feedback_md
    capped = sonar_verdict([], MAX_ISSUES + 1, "OK")
    assert (capped.passed, capped.summary) == (False, f"sonar: too many open issues to read ({MAX_ISSUES + 1})")


def test_hotspots_on_changed_lines() -> None:
    near = SonarHotspot("H1", "java:S2068", "hard-coded password", A, 12)
    far = SonarHotspot("H2", "java:S2068", "x", A, 40)
    kept = hotspots_on_changed_lines([near, far], {A: {12}})
    assert kept == [near]
    body = hotspots_md(kept)
    assert body.startswith("# Security hotspots on changed lines\n")
    assert f"- {A}:12: hard-coded password [java:S2068]" in body


def test_issue_filter_huge_end_line_is_fast() -> None:
    import time

    start = time.monotonic()
    kept = issues_on_changed_lines([_issue(start=1, end=2_000_000_000)], {A: {5}}, set())
    assert len(kept) == 1
    assert issues_on_changed_lines([_issue(start=6, end=200_000_000)], {A: {5}}, set()) == []
    assert time.monotonic() - start < 1
