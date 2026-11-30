"""JaCoCo XML: per source file, the executable lines and whether any instruction on them ran."""

from pathlib import Path

from app.gates.reports.xmlsafe import ReportRejected, parse_xml


def parse_jacoco(path: Path) -> dict[str, dict[int, bool]]:
    """Key: `<package name>/<sourcefile name>`, e.g. `com/example/App.java`. Value: line number -> covered (ci > 0)."""
    root = parse_xml(path)
    if root.tag != "report":
        raise ReportRejected(f"unexpected JaCoCo root <{root.tag}>")
    result: dict[str, dict[int, bool]] = {}
    for package in root.iter("package"):
        prefix = package.get("name", "")
        for source in package.findall("sourcefile"):
            key = f"{prefix}/{source.get('name', '')}" if prefix else source.get("name", "")
            lines = result.setdefault(key, {})
            for line in source.findall("line"):
                try:
                    lines[int(line.get("nr", ""))] = int(line.get("ci", "0")) > 0
                except ValueError as exc:
                    raise ReportRejected("bad number in JaCoCo report") from exc
    return result
