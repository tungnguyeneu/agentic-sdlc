import os

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.clock import utcnow
from sdlc_control_plane.db.base import Base
from sdlc_control_plane.db.models import (
    ApprovalRequest,
    Artifact,
    AuditEvent,
    GateResult,
    Job,
    Repository,
    Run,
    StageResult,
    WorkItem,
)
from sdlc_control_plane.db.session import session_scope


def _drift(url: str) -> list[object]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return list(compare_metadata(MigrationContext.configure(conn), Base.metadata))
    finally:
        engine.dispose()


def test_migration_matches_models(sqlite_url: str) -> None:
    assert _drift(sqlite_url) == []


def test_create_full_chain(session_factory: sessionmaker[Session]) -> None:
    now = utcnow()
    with session_scope(session_factory) as s:
        repo = Repository(name="sample", url="file:///repos/sample.git")
        wi = WorkItem(repository=repo, base_branch="main")
        job = Job(work_item=wi, kind="initial", request_text="do it", entry_stage="plan", status="QUEUED")
        run = Run(job=job, status="QUEUED")
        sr = StageResult(run=run, stage="build", attempt=1, status="passed", started_at=now)
        s.add_all([repo, wi, job, run, sr])
        s.flush()
        s.add(GateResult(stage_result_id=sr.id, gate="junit", passed=True, summary="ok"))
        s.add(Artifact(run_id=run.id, name="plan.md", version=1, storage_ref="x", sha256="0" * 64))
        s.add(AuditEvent(actor="me", action="run.created", target=f"run:{run.id}", payload={"a": 1}))
        run_id = run.id
    with session_scope(session_factory) as s:
        loaded = s.get(Run, run_id)
        assert loaded is not None
        assert loaded.job.work_item.repository.url == "file:///repos/sample.git"
        assert loaded.job.work_item.repository.stack == "java"
        assert loaded.job.work_item.repository.autonomy_level == "supervised"
        assert loaded.job.work_item.repository.config == {}
        assert [r.stage for r in loaded.stage_results] == ["build"]
        assert loaded.created_at is not None


def test_approval_request_roundtrip(session_factory: sessionmaker[Session]) -> None:
    now = utcnow()
    with session_scope(session_factory) as s:
        repo = Repository(name="sample", url="file:///repos/sample.git")
        wi = WorkItem(repository=repo, base_branch="main", pr_url="http://localhost:3000/sdlc/x/pulls/1")
        run = Run(
            job=Job(work_item=wi, kind="initial", request_text="x", entry_stage="plan", status="QUEUED"),
            status="RUNNING",
        )
        s.add_all([repo, wi, run])
        s.flush()
        payload = {"summary": "plan v1", "options": ["approve", "reject"], "artifacts": [["plan.json", 1]]}
        s.add(
            ApprovalRequest(
                run_id=run.id,
                stage="plan",
                kind="plan",
                status="pending",
                payload=payload,
                requested_at=now,
                expires_at=now,
            )
        )
        run_id = run.id
    with session_scope(session_factory) as s:
        req = s.query(ApprovalRequest).filter_by(run_id=run_id).one()
        assert (req.kind, req.status, req.payload["artifacts"], req.decision, req.decision_data) == (
            "plan",
            "pending",
            [["plan.json", 1]],
            None,
            None,
        )
        assert s.query(WorkItem).one().pr_url == "http://localhost:3000/sdlc/x/pulls/1"


def test_repository_url_unique(session_factory: sessionmaker[Session]) -> None:
    with session_scope(session_factory) as s:
        s.add(Repository(name="a", url="u"))
    with pytest.raises(IntegrityError), session_scope(session_factory) as s:
        s.add(Repository(name="b", url="u"))
        s.flush()


def test_session_scope_rolls_back(session_factory: sessionmaker[Session]) -> None:
    with pytest.raises(RuntimeError), session_scope(session_factory) as s:
        s.add(Repository(name="a", url="u"))
        s.flush()
        raise RuntimeError("boom")
    with session_scope(session_factory) as s:
        assert s.query(Repository).count() == 0


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get("SDLC_TEST_DATABASE_URL"), reason="SDLC_TEST_DATABASE_URL not set")
def test_migration_matches_models_postgres(pg_url: str) -> None:
    assert _drift(pg_url) == []


def test_engine_does_not_log_sql(sqlite_url: str) -> None:
    """The OpenHands SDK sets every existing logger to INFO at import; SQL statements must not flood the logs."""
    import logging

    from sdlc_control_plane.db.session import make_engine

    logging.getLogger("sqlalchemy").setLevel(logging.INFO)  # what the SDK's logger setup does
    make_engine(sqlite_url).dispose()
    assert not logging.getLogger("sqlalchemy.engine.Engine").isEnabledFor(logging.INFO)
