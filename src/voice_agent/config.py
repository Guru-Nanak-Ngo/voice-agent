"""Service configuration, loaded from environment / .env (see .env.example)."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Guru Nanak Voice Agent"
    # Persona: the name the agent introduces itself with on every call
    agent_name: str = "Vinita"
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

    # Speech: ElevenLabs for both STT and TTS
    elevenlabs_api_key: SecretStr = SecretStr("")
    elevenlabs_voice_id: str = "c2o6EMV8s1tFM7gcj0mI"  # Vinita
    elevenlabs_stt_model: str = "scribe_v2_realtime"
    # eleven_v4_turbo speaks English and Swahili. eleven_flash_v2_5 is faster but has no Swahili;
    # Swahili or unknown-language calls then fall back to eleven_v4_turbo.
    elevenlabs_tts_model: str = "eleven_v4_turbo"

    # LLM: Gemini (Google AI Studio key) for the conversation and the emergency triage check
    google_api_key: SecretStr = SecretStr("")
    # flash-lite for now: the project key is free tier, where the Flash models time out (2026-11-29).
    # Switch to gemini-3.8-flash once billing is enabled and it passes tests/evals.
    llm_model: str = "gemini-3.5-flash-lite"
    triage_enabled: bool = True
    triage_model: str = "gemini-3.5-flash-lite"
    triage_min_confidence: float = 0.5
    triage_timeout_secs: float = 4.0

    @property
    def webhook_url(self) -> str:
        return self.backend_url.rstrip("/") + "/api/v1/voice/webhooks"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
