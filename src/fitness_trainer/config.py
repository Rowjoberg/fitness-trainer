"""Application settings loaded from environment variables and/or a .env file.

Secrets (e.g. DISCORD_WEBHOOK_URL) are never hardcoded; they come from the
environment or an untracked .env file (see .env.example).
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the fitness trainer."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    discord_webhook_url: str = ""
    timezone: str = "Australia/Sydney"
    program_profile: str = "default"
    log_level: str = "INFO"
    #: Local time (HH:MM) at which the ``schedule`` command fires daily.
    schedule_time: str = "07:00"
    #: JSON file recording the last successfully sent date (dedupe state).
    state_file: str = "state.json"


@lru_cache
def get_settings() -> Settings:
    """Return the cached Settings instance (reads env / .env once)."""
    return Settings()
