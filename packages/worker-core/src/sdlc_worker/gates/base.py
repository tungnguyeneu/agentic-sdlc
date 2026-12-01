"""Gate result shared by all gates (architecture §5)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class GateResult:
    gate: str
    passed: bool
    summary: str
    findings: tuple[str, ...] = ()
    feedback_md: str = ""  # a Markdown section for feedback-N.md; empty when the gate passed
    report_refs: tuple[str, ...] = ()  # the command log and the reports read
