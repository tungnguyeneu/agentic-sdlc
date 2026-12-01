"""Checkstyle XML: one `<file>` per source file, one `<error>` per violation."""

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sdlc_worker.gates.reports.xmlsafe import ReportRejected, parse_xml


@dataclass(frozen=True)
class Violation:
    file: str
    line: int
    column: int | None
    severity: str
    message: str
    source: str


def _int(value: str | None, default: int | None) -> int | None:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ReportRejected(f"bad number in Checkstyle report: {value[:40]!r}") from exc


def _relative(name: str, repo_root: Path) -> str:
    root = os.path.realpath(repo_root)
    absolute = os.path.normpath(name)
    for base in (str(repo_root), root):
        if absolute.startswith(base.rstrip(os.sep) + os.sep):
            return os.path.relpath(absolute, base)
    return name


def parse_checkstyle(paths: Sequence[Path], repo_root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for path in paths:
        root = parse_xml(path)
        if root.tag != "checkstyle":
            raise ReportRejected(f"unexpected Checkstyle root <{root.tag}>")
        for file in root.iter("file"):
            name = _relative(file.get("name", ""), repo_root)
            for error in file.findall("error"):
                violations.append(
                    Violation(
                        file=name,
                        line=_int(error.get("line"), 0) or 0,
                        column=_int(error.get("column"), None),
                        severity=error.get("severity", ""),
                        message=error.get("message", ""),
                        source=error.get("source", ""),
                    )
                )
    return violations
