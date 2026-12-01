from collections.abc import Mapping

from sdlc_worker.gates.diffcov import DiffCoverage, diff_coverage
from sdlc_worker.gates.reports.jacoco import JacocoLine


def _lines(raw: Mapping[str, Mapping[int, bool]]) -> dict[str, dict[int, JacocoLine]]:
    return {key: {n: JacocoLine(c) for n, c in lines.items()} for key, lines in raw.items()}


def test_diff_coverage_mapping() -> None:
    changed = {
        "src/main/java/com/example/A.java": {3, 4, 5},
        "src/main/java/com/example/sub/B.java": {7},
        "src/test/java/com/example/ATest.java": {1},
        "src/main/resources/x.properties": {1},
        "src/main/java/com/example/Iface.java": {2},
    }
    report = {
        "com/example/A.java": {3: True, 4: False},
        "com/example/sub/B.java": {7: True},
        "B.java": {7: False},
    }
    result = diff_coverage(changed, _lines(report), ["src/main/java"])
    assert result == DiffCoverage(covered=2, executable=3, uncovered={"src/main/java/com/example/A.java": [4]})
    assert result.ratio == 2 / 3


def test_no_executable_lines_is_full() -> None:
    result = diff_coverage({"src/test/java/ATest.java": {1, 2}}, {}, ["src/main/java"])
    assert (result.executable, result.ratio) == (0, 1.0)


def test_uncovered_lines_sorted() -> None:
    result = diff_coverage(
        {"src/main/java/A.java": {9, 2, 5}}, _lines({"A.java": {2: False, 5: True, 9: False}}), ["src/main/java"]
    )
    assert result.uncovered == {"src/main/java/A.java": [2, 9]}


BRANCHY = {"A.java": {7: JacocoLine(True, branches=2, covered_branches=1), 8: JacocoLine(False)}}
CHANGED = {"src/main/java/A.java": {7, 8}}


def test_diff_coverage_counts_branches() -> None:
    assert diff_coverage(CHANGED, BRANCHY, ["src/main/java"]).ratio == 1 / 2
    result = diff_coverage(CHANGED, BRANCHY, ["src/main/java"], branches=True)
    assert (result.covered, result.executable, result.covered_branches, result.branches) == (1, 2, 1, 2)
    assert result.ratio == (1 + 1) / (2 + 2)
    assert result.missed_branches == {"src/main/java/A.java": {7: (1, 2)}}
    assert result.uncovered == {"src/main/java/A.java": [8]}


def test_diff_coverage_branches_off_ignores_mb() -> None:
    assert diff_coverage(CHANGED, BRANCHY, ["src/main/java"]).missed_branches == {}
