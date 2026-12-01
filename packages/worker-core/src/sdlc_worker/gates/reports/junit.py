"""JUnit XML (Gradle and Surefire): `<testsuite>` or `<testsuites>` roots."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import Element

from sdlc_worker.gates.reports.xmlsafe import ReportRejected, parse_xml

MAX_MESSAGE_CHARS = 2000


@dataclass(frozen=True)
class FailedTest:
    classname: str
    name: str
    kind: str  # "failure" or "error"
    message: str
    type: str = ""  # the exception class, from the `type` attribute (red gate)


@dataclass(frozen=True)
class TestSummary:
    __test__ = False  # not a pytest class

    tests: int
    failures: int
    errors: int
    skipped: int
    failed: tuple[FailedTest, ...]


def _suites(root: Element) -> Iterator[Element]:
    if root.tag == "testsuite":
        yield root
    elif root.tag == "testsuites":
        yield from root.iter("testsuite")
    else:
        raise ReportRejected(f"unexpected JUnit root <{root.tag}>")


def _message(node: Element) -> str:
    """The `message` attribute, else the first line of the body (the stack trace's headline)."""
    message = node.get("message")
    if message is None:
        lines = (node.text or "").strip().splitlines()
        message = lines[0] if lines else ""
    return message[:MAX_MESSAGE_CHARS]


def parse_junit(paths: Sequence[Path]) -> TestSummary:
    tests = failures = errors = skipped = 0
    failed: list[FailedTest] = []
    for path in paths:
        for suite in _suites(parse_xml(path)):
            for case in suite.findall("testcase"):
                tests += 1
                classname, name = case.get("classname", ""), case.get("name", "")
                if case.find("skipped") is not None:
                    skipped += 1
                for kind in ("failure", "error"):
                    node = case.find(kind)
                    if node is not None:
                        if kind == "failure":
                            failures += 1
                        else:
                            errors += 1
                        failed.append(FailedTest(classname, name, kind, _message(node), node.get("type", "")))
    return TestSummary(tests, failures, errors, skipped, tuple(failed))


def test_outcomes(paths: Sequence[Path]) -> dict[str, str]:
    """`classname.name` -> "passed", "failed" (failure or error) or "skipped", for every test case."""
    outcomes: dict[str, str] = {}
    for path in paths:
        for suite in _suites(parse_xml(path)):
            for case in suite.findall("testcase"):
                key = f"{case.get('classname', '')}.{case.get('name', '')}"
                if case.find("failure") is not None or case.find("error") is not None:
                    outcomes[key] = "failed"
                elif case.find("skipped") is not None:
                    outcomes[key] = "skipped"
                else:
                    outcomes.setdefault(key, "passed")
    return outcomes


test_outcomes.__test__ = False  # type: ignore[attr-defined]  # not a pytest test
