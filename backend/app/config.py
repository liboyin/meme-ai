from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file."""

    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-6-luna"
    db_path: str = "memes.db"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide cached settings, read from the environment once.

    Call sites read settings through this factory rather than a module-level
    singleton, so tests can point the app at a fresh environment with
    ``get_settings.cache_clear()`` instead of reloading every module.

    Returns:
        The cached Settings instance.
    """
    return Settings()
