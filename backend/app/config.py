from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class EnvSettings(BaseSettings):
    """Values come from the environment, then from .env at the repository root."""

    # hide_input_in_errors keeps secrets out of validation errors.
    # env_ignore_empty treats a blank value as not set.
    model_config = SettingsConfigDict(
        env_file=ENV_FILE, extra="ignore", hide_input_in_errors=True, env_ignore_empty=True
    )


class MigrationSettings(EnvSettings):
    """Kept out of Settings, so the app never loads the table owner's password."""

    migration_database_url: SecretStr


class DatabaseSettings(EnvSettings):
    database_url: SecretStr


class Settings(DatabaseSettings):
    # No default, so a server that forgets it does not start.
    app_env: Literal["local", "staging", "production"]

    llm_base_url: str
    llm_api_key: SecretStr
    router_model: str
    reply_model: str
    embedding_model: str
    embedding_dimensions: int = 1024

    # Prompt and reply together. Ollama must be started with at least this much.
    llm_context_tokens: int = Field(default=8192, gt=0)
    llm_max_output_tokens: int = Field(default=1024, gt=0)
    llm_timeout_seconds: float = Field(default=30, gt=0)
    # Not every model accepts these, so they are sent only when set.
    llm_temperature: float | None = Field(default=None, ge=0, le=0.2)
    router_reasoning_effort: str | None = None
    reply_reasoning_effort: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
