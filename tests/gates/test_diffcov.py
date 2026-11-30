from app.gates.diffcov import DiffCoverage, diff_coverage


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
    result = diff_coverage(changed, report, ["src/main/java"])
    assert result == DiffCoverage(covered=2, executable=3, uncovered={"src/main/java/com/example/A.java": [4]})
    assert result.ratio == 2 / 3


def test_no_executable_lines_is_full() -> None:
    result = diff_coverage({"src/test/java/ATest.java": {1, 2}}, {}, ["src/main/java"])
    assert (result.executable, result.ratio) == (0, 1.0)


def test_uncovered_lines_sorted() -> None:
    result = diff_coverage(
        {"src/main/java/A.java": {9, 2, 5}}, {"A.java": {2: False, 5: True, 9: False}}, ["src/main/java"]
    )
    assert result.uncovered == {"src/main/java/A.java": [2, 9]}
