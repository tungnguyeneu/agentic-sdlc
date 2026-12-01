import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

REPO_ROOT = Path(__file__).resolve().parents[3]


def _cfg(url: str | None = None) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    if url is not None:
        cfg.attributes["database_url"] = url
    return cfg


HEAD = ScriptDirectory.from_config(_cfg()).get_current_head()


def _version(url: str) -> str | None:
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            if "alembic_version" not in inspect(c).get_table_names():
                return None
            return c.execute(text("select version_num from alembic_version")).scalar()
    finally:
        engine.dispose()


def test_upgrade_head_sqlite(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_cfg(url), "head")
    assert _version(url) == HEAD


def test_upgrade_twice_is_noop(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_cfg(url), "head")
    command.upgrade(_cfg(url), "head")
    assert _version(url) == HEAD


def test_downgrade_base(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_cfg(url), "head")
    command.downgrade(_cfg(url), "base")
    assert _version(url) is None


def test_url_from_settings_with_percent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'a%20b.db'}"
    monkeypatch.setenv("SDLC_DATABASE_URL", url)
    command.upgrade(_cfg(), "head")
    assert _version(url) == HEAD


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get("SDLC_TEST_DATABASE_URL"), reason="SDLC_TEST_DATABASE_URL not set")
def test_upgrade_head_postgres() -> None:
    url = os.environ["SDLC_TEST_DATABASE_URL"]
    command.upgrade(_cfg(url), "head")
    assert _version(url) == HEAD


def test_migration_0003_adds_usage_columns(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_cfg(url), "head")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            columns = {col["name"] for col in inspect(c).get_columns("stage_result")}
        assert {"input_tokens", "output_tokens", "cost_usd"} <= columns
    finally:
        engine.dispose()
    command.downgrade(_cfg(url), "0002")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            columns = {col["name"] for col in inspect(c).get_columns("stage_result")}
        assert not {"input_tokens", "output_tokens", "cost_usd"} & columns
    finally:
        engine.dispose()


def test_0007_sets_docker_on_existing_runs(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_cfg(url), "0006")
    engine = create_engine(url)
    try:
        with engine.begin() as c:
            c.execute(
                text(
                    "insert into repository (id, name, url, stack, autonomy_level, config, created_at) "
                    "values (1, 'r', 'file:///r.git', 'java', 'supervised', '{}', '2026-12-01')"
                )
            )
            c.execute(
                text(
                    "insert into work_item (id, repository_id, base_branch, status, created_at) "
                    "values (1, 1, 'main', 'open', '2026-12-01')"
                )
            )
            c.execute(
                text(
                    "insert into job (id, work_item_id, kind, request_text, entry_stage, status, created_at) "
                    "values (1, 1, 'initial', 'x', 'plan', 'DONE', '2026-12-01')"
                )
            )
            c.execute(text("insert into run (id, job_id, status, created_at) values (1, 1, 'DONE', '2026-12-01')"))
    finally:
        engine.dispose()
    command.upgrade(_cfg(url), "head")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            assert c.execute(text("select launcher from run where id = 1")).scalar() == "docker"
    finally:
        engine.dispose()
    command.downgrade(_cfg(url), "0006")
    engine = create_engine(url)
    try:
        with engine.connect() as c:
            assert "launcher" not in {col["name"] for col in inspect(c).get_columns("run")}
    finally:
        engine.dispose()
