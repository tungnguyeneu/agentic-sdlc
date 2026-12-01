"""Application settings from SDLC_* environment variables and the .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SDLC_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc"
    local_user: str = "me"
    dispatcher_enabled: bool = True
    dispatch_interval_s: float = 1.0
    max_parallel_runs: int = 2
    heartbeat_timeout_s: int = 300
    work_dir: Path = Path.home() / ".cache" / "agentic-sdlc"
    git_author_name: str = "sdlc-bot"
    git_author_email: str = "sdlc-bot@localhost"
    git_base_url: str = "http://localhost:3000"
    git_username: str = "sdlc-bot"  # the user the push token belongs to
    git_token_file: Path | None = None  # worker: the bot's push token lives in this file
    git_api_token_file: Path | None = None  # control plane only: PR creation; None: no PR is opened
    approval_expiry_h: float = Field(24, gt=0)  # a pending human request parks the run after this many hours
    # The built UI (`cd web && npx ng build`); not served while it has no index.html.
    web_dir: Path | None = Path(__file__).resolve().parents[2] / "web" / "dist" / "web" / "browser"
    # Workers in containers (M8): the control plane URL they call, the launcher and the container limits.
    launcher: Literal["local", "docker"] = "local"  # the default for runs that do not name one
    launchers: str = "local,docker"  # the launchers runs may ask for, comma-separated
    local_worker_cmd: str = "sdlc-worker"  # the `local` launcher's worker command (split like a shell would)
    control_plane_url: str = "http://127.0.0.1:8100"
    run_token_file: Path | None = None  # in the container: the run-scoped token for the internal API
    docker_bin: str = "docker"
    docker_network: str = "host"  # V1 dev: workers reach 127.0.0.1 (control plane, Gitea, Sonar); see §12.3
    worker_cpus: float = Field(2, gt=0)
    worker_memory: str = "4g"
    worker_pids: int = Field(1024, ge=64)
    worker_image_tag: str = "dev"
    java_home: Path | None = None  # JDK for gate commands; None: the JDK on PATH
    build_timeout_s: float = 1800
    llm_model: str | None = None  # LiteLLM model string; agent stages are off while unset
    llm_base_url: str | None = None  # optional provider base URL or gateway
    llm_api_key_file: Path | None = None  # the key lives in this file, never in an environment variable
    # USD per million tokens, for models LiteLLM has no price for (e.g. new OpenRouter models); None: LiteLLM's price
    llm_input_cost_per_mtok: float | None = None
    llm_output_cost_per_mtok: float | None = None
    sonar_url: str | None = None  # the Sonar stage is skipped while unset
    sonar_edition: Literal["community", "enterprise"] = "community"
    sonar_token_file: Path | None = None  # the token lives in this file, never in an environment variable
    sonar_task_timeout_s: float = 300  # wait for the server's background task after a scan

    @field_validator(
        "llm_model",
        "llm_base_url",
        "llm_api_key_file",
        "llm_input_cost_per_mtok",
        "llm_output_cost_per_mtok",
        "sonar_url",
        "sonar_token_file",
        "git_token_file",
        "git_api_token_file",
        "web_dir",
        "run_token_file",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


LAUNCHERS = frozenset({"local", "docker"})


def allowed_launchers(settings: Settings) -> frozenset[str]:
    """The launchers runs may ask for (`SDLC_LAUNCHERS`); the default `SDLC_LAUNCHER` must be one of them."""
    names = frozenset(name.strip() for name in settings.launchers.split(",") if name.strip())
    unknown = names - LAUNCHERS
    if unknown:
        raise ValueError(f"unknown launcher(s) in SDLC_LAUNCHERS: {', '.join(sorted(unknown))}")
    if settings.launcher not in names:
        raise ValueError(f"SDLC_LAUNCHER={settings.launcher} is not in SDLC_LAUNCHERS={settings.launchers}")
    return names


@lru_cache
def get_settings() -> Settings:
    return Settings()
