"""M4/M5 acceptance: from a written spec, real agents implement a feature on the sample repository with green gates,
a green review and a green Sonar gate ("ready for PR").

Costs money and needs the LLM settings (SDLC_LLM_MODEL, SDLC_LLM_API_KEY_FILE, optional SDLC_LLM_BASE_URL) and the
Sonar settings (SDLC_SONAR_URL, SDLC_SONAR_TOKEN_FILE), from the environment or .env, a JDK and the network:
`SDLC_LLM_TESTS=1 SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m llm -s`.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from sdlc_contract.plan import PlanDoc
from sdlc_contract.states import RunStatus, Stage
from sdlc_control_plane.core.settings import Settings
from sdlc_worker.gates.plan import PLAN_PATH
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.wiring import build_worker
from sdlc_worker.workspaces import repo_cache_dir
from tests.integration.e2e.test_java_gates import SAMPLE, _java_home
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.workspace.gitrepo import make_remote_from_dir

pytestmark = [pytest.mark.llm, pytest.mark.java, pytest.mark.sonar]

REQUEST = (
    "Add GreetingService.farewell(String name) returning 'Goodbye, <name>!' and GET /farewell?name=<name> "
    "returning it as plain text; reject a blank or missing name with HTTP 400."
)


def test_feature_from_spec(tmp_path: Path, java_build_cache: Path) -> None:
    settings = Settings(work_dir=tmp_path / "work", java_home=_java_home())
    if settings.llm_model is None or settings.llm_api_key_file is None:
        pytest.skip("set SDLC_LLM_MODEL and SDLC_LLM_API_KEY_FILE")
    if settings.sonar_url is None or settings.sonar_token_file is None:
        pytest.skip("set SDLC_SONAR_URL and SDLC_SONAR_TOKEN_FILE")
    url = make_remote_from_dir(tmp_path / "remote", SAMPLE)
    shared = repo_cache_dir(settings.work_dir, url)
    shared.parent.mkdir(parents=True)
    shared.symlink_to(java_build_cache, target_is_directory=True)
    client = RecordingClient(repository_url=url, autonomy="autonomous")  # no approvals; escalations still ask
    client.job = replace(client.job, request_text=REQUEST, config={"sonar": {"project_key": "sdlc-e2e-llm"}})

    worker = build_worker(WorkerSettings(**{name: getattr(settings, name) for name in WorkerSettings.model_fields}))
    status = worker(1, client)

    reports = [a[1] for a in client.names("stage_finished")]
    tokens = sum((r.input_tokens or 0) + (r.output_tokens or 0) for r in reports)
    cost = sum(r.cost_usd or 0.0 for r in reports)
    print(f"\nstatus {status}; {len(reports)} stage result(s); {tokens} tokens; ${cost:.4f}")
    for report in reports:
        print(f"  {report.stage:<10} passed={report.passed} {report.summary!r}")
    assert status is RunStatus.DONE, client.calls[-1]

    repo = settings.work_dir / "runs" / "1" / "repo"
    plan = PlanDoc.model_validate(json.loads((repo / PLAN_PATH).read_text()))
    assert len(plan.acceptance_criteria) >= 2
    new_tests = [p for p in (repo / "src" / "test").rglob("*.java") if not (SAMPLE / p.relative_to(repo)).exists()]
    assert new_tests or "farewell" in "".join(p.read_text() for p in (repo / "src" / "test").rglob("*.java"))
    final = {r.stage: r for r in reports}
    assert all(final[s].passed for s in (Stage.BUILD, Stage.STYLE, Stage.COVERAGE, Stage.REVIEW, Stage.SONAR))
    assert all((final[s].input_tokens or 0) > 0 for s in (Stage.PLAN, Stage.TESTS, Stage.IMPLEMENT, Stage.REVIEW))
    assert (final[Stage.SONAR].summary or "").startswith("sonar: 0 issue(s)"), final[Stage.SONAR].summary
    assert any(a[1].startswith("review-") for a in client.names("put_artifact"))
    assert (final[Stage.PR].summary or "").startswith("pr: pushed"), final[Stage.PR].summary
