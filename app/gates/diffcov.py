"""Diff coverage: of the changed lines a coverage report knows as executable, how many ran (architecture §5)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DiffCoverage:
    covered: int
    executable: int
    uncovered: dict[str, list[int]] = field(default_factory=dict)

    @property
    def ratio(self) -> float:
        return 1.0 if self.executable == 0 else self.covered / self.executable


def _report_key(path: str, source_roots: Sequence[str]) -> str | None:
    for root in source_roots:
        prefix = root.rstrip("/") + "/"
        if path.startswith(prefix):
            return path[len(prefix) :]
    return None


def diff_coverage(
    changed: Mapping[str, set[int]],
    report: Mapping[str, Mapping[int, bool]],
    source_roots: Sequence[str],
) -> DiffCoverage:
    """`changed`: repo-relative path -> line numbers. `report`: path below a source root -> line -> covered.

    Paths outside the source roots are ignored. Lines the report does not list are not executable.
    """
    covered = executable = 0
    uncovered: dict[str, list[int]] = {}
    for path in sorted(changed):
        key = _report_key(path, source_roots)
        if key is None:
            continue
        lines = report.get(key, {})
        for number in sorted(changed[path]):
            if number not in lines:
                continue
            executable += 1
            if lines[number]:
                covered += 1
            else:
                uncovered.setdefault(path, []).append(number)
    return DiffCoverage(covered=covered, executable=executable, uncovered=uncovered)
