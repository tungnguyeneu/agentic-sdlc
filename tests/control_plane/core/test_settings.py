from pathlib import Path

import pytest

from sdlc_control_plane.core.settings import Settings


def test_defaults_without_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SDLC_DATABASE_URL", raising=False)
    monkeypatch.delenv("SDLC_LOCAL_USER", raising=False)
    s = Settings(_env_file=None)
    assert s.database_url == "postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc"
    assert s.local_user == "me"


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDLC_DATABASE_URL", "sqlite:///x.db")
    assert Settings(_env_file=None).database_url == "sqlite:///x.db"


def test_unknown_future_variables_are_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("SDLC_LOCAL_USER", raising=False)
    env = tmp_path / ".env"
    env.write_text("SDLC_GIT_TOKEN=abc\nSDLC_LLM_API_KEY=xyz\nSDLC_LOCAL_USER=alice\n")
    monkeypatch.setenv("SDLC_SONAR_URL", "http://localhost:9000")
    s = Settings(_env_file=env)
    assert s.local_user == "alice"


def test_env_example_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SDLC_DATABASE_URL", raising=False)
    monkeypatch.delenv("SDLC_LOCAL_USER", raising=False)
    s = Settings(_env_file=Path(__file__).resolve().parents[3] / ".env.example")
    assert s.local_user == "me"
    assert s.database_url == "postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc"


def test_dispatcher_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DISPATCHER_ENABLED", "DISPATCH_INTERVAL_S", "MAX_PARALLEL_RUNS", "HEARTBEAT_TIMEOUT_S"):
        monkeypatch.delenv(f"SDLC_{name}", raising=False)
    s = Settings(_env_file=None)
    assert s.dispatcher_enabled is True
    assert s.dispatch_interval_s == 1.0
    assert s.max_parallel_runs == 2
    assert s.heartbeat_timeout_s == 300


def test_llm_settings_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY_FILE"):
        monkeypatch.delenv(f"SDLC_{name}", raising=False)
    s = Settings(_env_file=None)
    assert (s.llm_model, s.llm_base_url, s.llm_api_key_file) == (None, None, None)


def test_blank_llm_model_means_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDLC_LLM_MODEL", "")
    assert Settings(_env_file=None).llm_model is None


def test_llm_price_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDLC_LLM_INPUT_COST_PER_MTOK", "2")
    monkeypatch.setenv("SDLC_LLM_OUTPUT_COST_PER_MTOK", "")
    s = Settings(_env_file=None)
    assert (s.llm_input_cost_per_mtok, s.llm_output_cost_per_mtok) == (2.0, None)


def test_settings_sonar_blank_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("URL", "TOKEN_FILE", "EDITION", "TASK_TIMEOUT_S"):
        monkeypatch.delenv(f"SDLC_SONAR_{name}", raising=False)
    s = Settings(_env_file=None)
    assert (s.sonar_url, s.sonar_token_file, s.sonar_edition, s.sonar_task_timeout_s) == (None, None, "community", 300)
    monkeypatch.setenv("SDLC_SONAR_URL", " ")
    monkeypatch.setenv("SDLC_SONAR_TOKEN_FILE", "")
    s = Settings(_env_file=None)
    assert (s.sonar_url, s.sonar_token_file) == (None, None)
    monkeypatch.setenv("SDLC_SONAR_EDITION", "enterprise")
    assert Settings(_env_file=None).sonar_edition == "enterprise"


def test_settings_git_files_and_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TOKEN_FILE", "API_TOKEN_FILE", "USERNAME"):
        monkeypatch.delenv(f"SDLC_GIT_{name}", raising=False)
    monkeypatch.delenv("SDLC_APPROVAL_EXPIRY_H", raising=False)
    s = Settings(_env_file=None)
    assert (s.git_token_file, s.git_api_token_file, s.git_username, s.approval_expiry_h) == (None, None, "sdlc-bot", 24)
    assert not hasattr(s, "git_api_token")
    monkeypatch.setenv("SDLC_GIT_TOKEN_FILE", "")
    monkeypatch.setenv("SDLC_GIT_API_TOKEN_FILE", " ")
    s = Settings(_env_file=None)
    assert (s.git_token_file, s.git_api_token_file) == (None, None)
    monkeypatch.setenv("SDLC_APPROVAL_EXPIRY_H", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_settings_launcher_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "LAUNCHER",
        "DOCKER_NETWORK",
        "WORKER_CPUS",
        "WORKER_MEMORY",
        "WORKER_PIDS",
        "WORKER_IMAGE_TAG",
        "CONTROL_PLANE_URL",
        "RUN_TOKEN_FILE",
    ):
        monkeypatch.delenv(f"SDLC_{name}", raising=False)
    s = Settings(_env_file=None)
    assert (s.launcher, s.docker_network, s.worker_cpus, s.worker_memory, s.worker_pids, s.worker_image_tag) == (
        "local",
        "host",
        2,
        "4g",
        1024,
        "dev",
    )
    assert (s.control_plane_url, s.run_token_file, s.docker_bin) == ("http://127.0.0.1:8100", None, "docker")


def test_allowed_launchers() -> None:
    import pytest

    from sdlc_control_plane.core.settings import allowed_launchers

    assert allowed_launchers(Settings(_env_file=None)) == {"local", "docker"}
    assert allowed_launchers(Settings(_env_file=None, launcher="docker", launchers="docker")) == {"docker"}
    with pytest.raises(ValueError, match="not in SDLC_LAUNCHERS"):
        allowed_launchers(Settings(_env_file=None, launcher="local", launchers="docker"))
    with pytest.raises(ValueError, match="unknown launcher"):
        allowed_launchers(Settings(_env_file=None, launchers="local,k8s"))
