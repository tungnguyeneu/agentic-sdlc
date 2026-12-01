"""JaCoCo XML: per source file, the executable lines, whether any instruction on them ran, and their branches."""

from dataclasses import dataclass
from pathlib import Path

from sdlc_worker.gates.reports.xmlsafe import ReportRejected, parse_xml


@dataclass(frozen=True)
class JacocoLine:
    covered: bool  # any instruction on the line ran (ci > 0)
    branches: int = 0  # mb + cb
    covered_branches: int = 0  # cb


def _int(value: str | None) -> int:
    try:
        return int(value or "0")
    except ValueError as exc:
        raise ReportRejected("bad number in JaCoCo report") from exc


def parse_jacoco(path: Path) -> dict[str, dict[int, JacocoLine]]:
    """Key: `<package name>/<sourcefile name>`, e.g. `com/example/App.java`. Value: line number -> coverage."""
    root = parse_xml(path)
    if root.tag != "report":
        raise ReportRejected(f"unexpected JaCoCo root <{root.tag}>")
    result: dict[str, dict[int, JacocoLine]] = {}
    for package in root.iter("package"):
        prefix = package.get("name", "")
        for source in package.findall("sourcefile"):
            key = f"{prefix}/{source.get('name', '')}" if prefix else source.get("name", "")
            lines = result.setdefault(key, {})
            for line in source.findall("line"):
                if line.get("nr") is None:
                    raise ReportRejected("bad number in JaCoCo report")
                missed, covered = _int(line.get("mb")), _int(line.get("cb"))
                lines[_int(line.get("nr"))] = JacocoLine(_int(line.get("ci")) > 0, missed + covered, covered)
    return result
