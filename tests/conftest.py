"""Shared fixtures: migrated SQLite database and an isolated Postgres schema."""

import os

# Before anything imports LiteLLM (some test modules import the SDK directly): never load the developer's .env.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

import uuid  # noqa: E402
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.db.session import make_engine, make_session_factory

REPO_ROOT = Path(__file__).resolve().parents[1]


def migrate(url: str) -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


@pytest.fixture(autouse=True)
def _isolated_work_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never the developer's work dir: a live control plane keeps run secrets there, and the docker launcher's
    startup cleanup acts on it (tests/test_isolation.py)."""
    monkeypatch.setenv("SDLC_WORK_DIR", str(tmp_path_factory.mktemp("sdlc-work")))


@pytest.fixture
def sqlite_url(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'test.db'}"
    migrate(url)
    return url


@pytest.fixture
def session_factory(sqlite_url: str) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(sqlite_url)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def pg_url() -> Iterator[str]:
    base = os.environ.get("SDLC_TEST_DATABASE_URL")
    if not base:
        pytest.skip("SDLC_TEST_DATABASE_URL not set")
    schema = f"t_{uuid.uuid4().hex[:12]}"
    admin = create_engine(base)
    with admin.begin() as c:
        c.execute(text(f'CREATE SCHEMA "{schema}"'))
    sep = "&" if "?" in base else "?"
    url = f"{base}{sep}options=-csearch_path%3D{schema}"
    try:
        migrate(url)
        yield url
    finally:
        with admin.begin() as c:
            c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


JAVA_TESTS_CACHE = REPO_ROOT / ".cache" / "java-tests"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Slow or costly tests are opt-in: Java with SDLC_JAVA_TESTS=1, real LLM with SDLC_LLM_TESTS=1, a real Sonar
    server with SDLC_SONAR_TESTS=1, the dev Gitea with SDLC_GITEA_TESTS=1."""
    for marker, variable, what in (
        ("java", "SDLC_JAVA_TESTS", "the Java end-to-end tests"),
        ("llm", "SDLC_LLM_TESTS", "the real-LLM tests"),
        ("sonar", "SDLC_SONAR_TESTS", "the tests against a real SonarQube server"),
        ("gitea", "SDLC_GITEA_TESTS", "the tests against the dev Gitea"),
        ("docker", "SDLC_DOCKER_TESTS", "the Docker image and container tests"),
    ):
        if os.environ.get(variable) == "1":
            continue
        skip = pytest.mark.skip(reason=f"set {variable}=1 to run {what}")
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)


@pytest.fixture(scope="session")
def java_build_cache() -> Path:
    """One Gradle cache for the whole session (`<repo>/.cache/java-tests`, git-ignored), so dependencies and the
    Gradle distribution download once."""
    JAVA_TESTS_CACHE.mkdir(parents=True, exist_ok=True)
    return JAVA_TESTS_CACHE


@pytest.fixture(autouse=True)
def _no_llm_from_dev_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never pick up the developer's LLM settings from `.env` (agent stages would call a real model).
    Environment variables win over `.env`, and a blank model means agent stages are off. Real-LLM tests opt out."""
    if request.node.get_closest_marker("llm") is None:
        monkeypatch.setenv("SDLC_LLM_MODEL", "")


@pytest.fixture(autouse=True)
def _no_sonar_from_dev_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never scan against the developer's Sonar server from `.env`; real-Sonar tests opt out."""
    if request.node.get_closest_marker("sonar") is None:
        monkeypatch.setenv("SDLC_SONAR_URL", "")
