"""Environment-backed settings shared by backend components."""

from dataclasses import dataclass
from functools import lru_cache
import os

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    """Non-secret runtime settings for the local project skeleton."""

    environment: str
    log_level: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load safe settings from process environment and an optional local .env."""
    load_dotenv(override=False)

    environment = os.getenv("GITNEXUS_ENV", "development").strip().lower()
    if environment not in {"development", "test", "production"}:
        raise ValueError("GITNEXUS_ENV must be development, test, or production")

    log_level = os.getenv("GITNEXUS_LOG_LEVEL", "INFO").strip().upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("GITNEXUS_LOG_LEVEL must be a standard Python log level")

    return Settings(environment=environment, log_level=log_level)
