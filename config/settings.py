"""Config — all secrets from env vars."""

from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # AI Provider (supports both Gemini and OpenAI)
    gemini_api_key: str = ""
    openai_api_key: str = ""
    default_provider: str = "gemini"  # "gemini" or "openai"
    ai_timeout_seconds: float = 120

    # Server
    host: str = "127.0.0.1"  # The API has no login; expose it deliberately
    port: int = 8000
    log_level: str = "info"
    cors_origins: str = ""  # Comma-separated origins allowed to call from a browser

    # GitHub integration
    github_webhook_secret: Optional[str] = None

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


settings = Settings()
