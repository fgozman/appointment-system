from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration from environment variables (DEPLOYMENT.md 6.1)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_env: Literal["local", "ci", "staging", "production"] = "local"
    database_url: str = Field(min_length=1)
    log_level: str = "INFO"
