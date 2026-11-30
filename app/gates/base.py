"""Gate result shared by all gates (architecture §5). M3 adds report references and feedback."""

from dataclasses import dataclass


@dataclass(frozen=True)
class GateResult:
    gate: str
    passed: bool
    summary: str
    findings: tuple[str, ...] = ()
