"""Worker settings from SDLC_* environment variables (never a .env file): no database, launcher or Git API token.

Secrets are file paths only; the worker reads the files when it needs them.
"""

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SDLC_", env_file=None, extra="ignore")

    work_dir: Path = Path.home() / ".cache" / "agentic-sdlc"
    git_author_name: str = "sdlc-bot"
    git_author_email: str = "sdlc-bot@localhost"
    git_username: str = "sdlc-bot"  # the user the push token belongs to
    git_token_file: Path | None = None  # the bot's push token lives in this file
    java_home: Path | None = None  # JDK for gate commands; None: the JDK on PATH
    build_timeout_s: float = 1800
    llm_model: str | None = None  # LiteLLM model string; agent stages are off while unset
    llm_base_url: str | None = None
    llm_api_key_file: Path | None = None  # the key lives in this file, never in an environment variable
    llm_input_cost_per_mtok: float | None = None
    llm_output_cost_per_mtok: float | None = None
    sonar_url: str | None = None  # the Sonar stage is skipped while unset
    sonar_edition: Literal["community", "enterprise"] = "community"
    sonar_token_file: Path | None = None
    sonar_task_timeout_s: float = Field(300, gt=0)
    prompts_dir: Path | None = None  # holds common/<step>/...; None: the checkout's prompts/ (images set it)

    @field_validator(
        "llm_model",
        "llm_base_url",
        "llm_api_key_file",
        "llm_input_cost_per_mtok",
        "llm_output_cost_per_mtok",
        "sonar_url",
        "sonar_token_file",
        "git_token_file",
        "java_home",
        "prompts_dir",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value
