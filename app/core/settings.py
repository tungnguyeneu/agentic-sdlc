"""Application settings from SDLC_* environment variables and the .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SDLC_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc"
    local_user: str = "me"


@lru_cache
def get_settings() -> Settings:
    return Settings()
