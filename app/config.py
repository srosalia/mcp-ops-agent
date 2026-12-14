from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_provider: Literal["anthropic", "openai", "mock"] = "anthropic"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-5-20250929"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    auto_fallback_to_mock: bool = True

    database_url: str = "sqlite:///./data/ops_agent.db"

    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 3
    llm_retry_base_delay: float = 0.4
    govph_live_fetch: bool = True
    govph_timeout_seconds: float = 8.0
    govph_cache_ttl_seconds: int = 900
    approval_secret: str = "dev-local-approval-secret-change-in-prod"
    log_level: str = "INFO"

    def effective_provider(self) -> Literal["anthropic", "openai", "mock"]:
        if self.llm_provider == "anthropic":
            if self.anthropic_api_key.strip():
                return "anthropic"
            return "mock" if self.auto_fallback_to_mock else "anthropic"
        if self.llm_provider == "openai":
            if self.openai_api_key.strip():
                return "openai"
            return "mock" if self.auto_fallback_to_mock else "openai"
        return "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
