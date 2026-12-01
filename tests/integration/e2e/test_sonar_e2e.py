"""The Sonar gate against a real SonarQube server on the sample repository (M5).

Needs a JDK, the network, and the dev server with `SDLC_SONAR_URL` and `SDLC_SONAR_TOKEN_FILE` (from the environment
or `.env`): `SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m sonar`.
"""

from pathlib import Path

import pytest

from sdlc_contract.states import RunStatus, Stage
from sdlc_control_plane.core.settings import Settings
from tests.integration.e2e.test_java_gates import FAST_CAPS, SERVICE, _edit, _feedback, _java_home, _reports, _run

pytestmark = [pytest.mark.java, pytest.mark.sonar]

CONFIG = {**FAST_CAPS, "sonar": {"project_key": "sdlc-e2e-sonar"}}


def _settings(tmp_path: Path) -> Settings:
    settings = Settings(work_dir=tmp_path / "work", java_home=_java_home())
    if settings.sonar_url is None or settings.sonar_token_file is None:
        pytest.skip("set SDLC_SONAR_URL and SDLC_SONAR_TOKEN_FILE")
    return settings


def test_sonar_gate_on_sample(tmp_path: Path, java_build_cache: Path) -> None:
    status, client = _run(tmp_path, java_build_cache, settings=_settings(tmp_path), config=CONFIG)
    assert status is RunStatus.DONE, client.calls[-1]
    summary = _reports(client)[Stage.SONAR].summary or ""
    assert summary.startswith("sonar: 0 issue(s) on changed lines (quality gate "), summary
    repo = tmp_path / "work" / "runs" / "1" / "repo"
    assert not (repo / ".sonar").exists() and not (repo / ".scannerwork").exists()


def test_sonar_issue_on_changed_line_feedback(tmp_path: Path, java_build_cache: Path) -> None:
    """`java:S1764` (identical sub-expressions on both sides of `||`; method calls are exempt) is in the 26.x
    default profile ("Sonar way core"). The line is covered, so build, style and coverage stay green: only Sonar
    fails."""

    def duplicate_condition(text: str) -> str:
        return text.replace("name == null || name.isBlank()", "name == null || name == null || name.isBlank()")

    implement = _edit(SERVICE, duplicate_condition)
    status, client = _run(tmp_path, java_build_cache, implement, settings=_settings(tmp_path), config=CONFIG)
    assert status is RunStatus.ESCALATED, client.calls[-1]
    assert (_reports(client)[Stage.SONAR].summary or "").startswith("sonar: 1 issue(s) on changed lines")
    feedback = _feedback(client)
    assert "## Sonar" in feedback and "java:S1764" in feedback and f"{SERVICE}:9:" in feedback, feedback
