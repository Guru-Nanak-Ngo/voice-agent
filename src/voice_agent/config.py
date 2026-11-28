"""Service configuration, loaded from environment / .env (see .env.example)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Guru Nanak Voice Agent"
    host: str = "0.0.0.0"
    port: int = 8100
    log_level: str = "INFO"

    agent_api_key: SecretStr
    public_ws_base_url: str = "ws://localhost:8100"
    session_connect_timeout_secs: int = 120
    session_retention_secs: int = 24 * 3600
    max_concurrent_sessions: int = 20

    backend_mode: Literal["mock", "http"] = "mock"
    backend_url: str = "http://localhost:8000"
    backend_token: SecretStr = SecretStr("")
    voice_webhook_secret: SecretStr
    send_transcripts: bool = False

    stt_provider: Literal["sarvam", "soniox"] = "sarvam"
    tts_provider: Literal["sarvam"] = "sarvam"
    llm_provider: Literal["openai", "anthropic"] = "openai"
    llm_model: str | None = None
    sarvam_api_key: SecretStr = SecretStr("")
    soniox_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")

    @property
    def webhook_url(self) -> str:
        return self.backend_url.rstrip("/") + "/api/v1/voice/webhooks"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
