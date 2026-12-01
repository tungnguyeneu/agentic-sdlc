"""Diff coverage: of the changed lines a coverage report knows as executable, how many ran (architecture §5).

With branches on, conditions count too, as Sonar counts them: (covered lines + covered branches) / (lines + branches).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sdlc_worker.gates.reports.jacoco import JacocoLine


@dataclass(frozen=True)
class DiffCoverage:
    covered: int
    executable: int
    uncovered: dict[str, list[int]] = field(default_factory=dict)
    covered_branches: int = 0
    branches: int = 0
    missed_branches: dict[str, dict[int, tuple[int, int]]] = field(default_factory=dict)  # path -> line -> (cb, total)

    @property
    def ratio(self) -> float:
        total = self.executable + self.branches
        return 1.0 if total == 0 else (self.covered + self.covered_branches) / total


def _report_key(path: str, source_roots: Sequence[str]) -> str | None:
    for root in source_roots:
        prefix = root.rstrip("/") + "/"
        if path.startswith(prefix):
            return path[len(prefix) :]
    return None


def diff_coverage(
    changed: Mapping[str, set[int]],
    report: Mapping[str, Mapping[int, JacocoLine]],
    source_roots: Sequence[str],
    *,
    branches: bool = False,
) -> DiffCoverage:
    """`changed`: repo-relative path -> line numbers. `report`: path below a source root -> line -> coverage.

    Paths outside the source roots are ignored. Lines the report does not list are not executable.
    """
    covered = executable = covered_branches = total_branches = 0
    uncovered: dict[str, list[int]] = {}
    missed: dict[str, dict[int, tuple[int, int]]] = {}
    for path in sorted(changed):
        key = _report_key(path, source_roots)
        if key is None:
            continue
        lines = report.get(key, {})
        for number in sorted(changed[path]):
            line = lines.get(number)
            if line is None:
                continue
            executable += 1
            if line.covered:
                covered += 1
            else:
                uncovered.setdefault(path, []).append(number)
            if branches and line.branches:
                total_branches += line.branches
                covered_branches += line.covered_branches
                if line.covered_branches < line.branches:
                    missed.setdefault(path, {})[number] = (line.covered_branches, line.branches)
    return DiffCoverage(covered, executable, uncovered, covered_branches, total_branches, missed)
