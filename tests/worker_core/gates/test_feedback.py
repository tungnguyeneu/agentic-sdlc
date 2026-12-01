from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.feedback import render_feedback


def test_render_feedback() -> None:
    results = [
        GateResult(
            gate="build", passed=False, summary="tests: 2 run, 1 failed", feedback_md="## Build and tests\n\n- a\n"
        ),
        GateResult(gate="style", passed=True, summary="style: 0 violation(s)", feedback_md="## should not appear\n"),
        GateResult(gate="coverage", passed=False, summary="coverage", feedback_md="## Coverage\n\n- b\n"),
    ]
    text = render_feedback(results, iteration=2)
    assert text.startswith("# Feedback 2\n\nThe following gates failed. Fix the code, not the tests.\n\n")
    assert text.index("## Build and tests") < text.index("## Coverage")
    assert "should not appear" not in text
