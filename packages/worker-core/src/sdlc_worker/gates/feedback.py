"""feedback-N.md: what the failed gates found, handed to the next Implement attempt (architecture §5)."""

from collections.abc import Sequence

from sdlc_worker.gates.base import GateResult


def render_feedback(results: Sequence[GateResult], *, iteration: int) -> str:
    sections = [r.feedback_md.rstrip("\n") + "\n" for r in results if not r.passed and r.feedback_md]
    header = f"# Feedback {iteration}\n\nThe following gates failed. Fix the code, not the tests.\n\n"
    return header + "\n".join(sections)
