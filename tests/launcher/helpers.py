"""Shared helpers for launcher tests."""

import functools
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core.queue import claim_run
from app.core.runs import RunService
from app.core.settings import Settings
from app.db.models import Run
from app.db.session import session_scope
from app.launcher.inprocess import WorkerFn
from sdlc_worker.pipeline import run_worker
from sdlc_worker.workspaces import local_workspace_factory
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote

# A stand-in for the Gradle wrapper: writes passing reports for the tasks it is given, so the real gates run
# end to end without a JDK. The Java end-to-end tests (tests/e2e) use the real sample repository.
FAKE_GRADLEW = """#!/bin/sh
for task in "$@"; do
  case "$task" in
    test)
      mkdir -p build/test-results/test
      echo '<testsuite tests="1"><testcase classname="com.example.AppTest" name="ok"/></testsuite>' \\
        > build/test-results/test/TEST-com.example.AppTest.xml ;;
    checkstyleMain)
      mkdir -p build/reports/checkstyle
      echo '<checkstyle version="10"/>' > build/reports/checkstyle/main.xml ;;
    jacocoTestReport)
      mkdir -p build/reports/jacoco/test
      echo '<report name="sample"/>' > build/reports/jacoco/test/jacocoTestReport.xml ;;
  esac
done
"""


def remote_url(tmp: Path) -> str:
    """A bare repository with the sample layout and a fake Gradle wrapper whose builds pass."""
    files = {**SAMPLE_FILES, "gradlew": FAKE_GRADLEW, ".gitignore": "build/\n.gradle/\n"}
    return make_remote(tmp / "remote", files, executable=("gradlew",))


def real_worker(tmp: Path) -> WorkerFn:
    """Git workspaces and dummy stages, no gates (the M2 pipeline): the sample layout has no build wrapper."""
    settings = Settings(_env_file=None, work_dir=tmp / "work")
    factory = local_workspace_factory(
        settings.work_dir, author_name=settings.git_author_name, author_email=settings.git_author_email
    )
    return functools.partial(run_worker, workspace_factory=factory)


def queue_run(factory: sessionmaker[Session], url: str = "file:///r.git", *, autonomy: str = "supervised") -> int:
    with session_scope(factory) as s:
        svc = RunService(s)
        repo = svc.create_repository(
            name="r", url=url, stack="java", build_tool=None, autonomy_level=autonomy, config={}, actor="me"
        )
        return svc.create_run(repository_id=repo.id, base_branch="main", request_text="x", actor="me").id


def claimed_run(factory: sessionmaker[Session], url: str = "file:///r.git") -> int:
    rid = queue_run(factory, url)
    with session_scope(factory) as s:
        claim_run(s, rid)
    return rid


def load(factory: sessionmaker[Session], run_id: int) -> Run:
    with session_scope(factory) as s:
        run = RunService(s).get_run(run_id)
        _ = run.stage_results, run.job.status
        return run
