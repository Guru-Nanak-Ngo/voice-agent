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
    session_connect_timeout_secs: int = 120
    session_retention_secs: int = 24 * 3600
    max_concurrent_sessions: int = 20

    # --- VoIP: Vinita registers as a SIP extension on the hospital's Asterisk PBX (SIP over WSS + WebRTC)
    sip_username: str = ""
    sip_password: SecretStr = SecretStr("")
    sip_domain: str = ""
    sip_ws_url: str = ""  # e.g. wss://pbx.example:8089/ws
    sip_stun_url: str | None = "stun:stun.l.google.com:19302"
    sip_display_name: str = "Guru Nanak Hospital"
    # How a patient's number is dialled through the PBX: {number}=+2547…, {local}=07…, {msisdn}=2547…
    sip_dial_format: str = "{local}"
    # Extensions Vinita transfers to (blind SIP transfer). Empty = no transfer, she gives the hospital number
    sip_transfer_reception: str = ""
    sip_transfer_emergency: str = ""
    sip_transfer_nurse: str = ""

    backend_mode: Literal["mock", "http"] = "mock"
    backend_url: str = "http://localhost:8000"
    backend_token: SecretStr = SecretStr("")
    voice_webhook_secret: SecretStr
    send_transcripts: bool = False
    # Developer console at /console: live transcripts, Vinita's replies, tool calls, triage, browser test calls.
    # Shows patient speech: keep it off in production unless access is restricted.
    console_enabled: bool = False

    # Speech: ElevenLabs for both STT and TTS
    elevenlabs_api_key: SecretStr = SecretStr("")
    elevenlabs_voice_id: str = "c2o6EMV8s1tFM7gcj0mI"  # Vinita
    elevenlabs_stt_model: str = "scribe_v2_realtime"
    # Primary speech-recognition language when a call's language is unknown ("en" or "sw"); the other is
    # always allowed as secondary. Scribe is never left to guess among all languages.
    stt_default_language: str = "sw"
    # Turn-taking (phone-tuned, see pipeline/services.py):
    vad_stop_secs: float = 0.2  # Pipecat VAD pause; keep at Pipecat's 0.2 (its turn logic assumes it)
    vad_min_volume: float = 0.6  # minimum loudness counted as speech (0-1)
    stt_commit_silence_secs: float = 0.8  # Scribe's own silence before it finalises a sentence
    turn_end_silence_secs: float = 1.0  # silence (after a transcript) that ends the caller's turn
    interrupt_min_words: int = 3  # words needed to interrupt Vinita while she speaks (echo/'yeah' guard)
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

    # Discharge follow-ups (POST /v1/followups): email + SMS through Pingram (pingram.io)
    hospital_name: str = "Guru Nanak Hospital"
    hospital_phone: str = ""  # shown in follow-ups ("call us on …"); empty = left out
    pingram_api_key: SecretStr = SecretStr("")  # secret key, pingram_sk_…; empty = follow-ups disabled
    pingram_base_url: str = "https://api.pingram.io"  # EU: https://api.eu.pingram.io · CA: https://api.ca.pingram.io
    pingram_notification_type: str = "discharge_followup"
    pingram_email_from_name: str = ""  # default: hospital_name
    pingram_email_from_address: str = ""  # a verified sender domain in Pingram; empty = Pingram's default
    pingram_email_reply_to: str = ""
    pingram_sms_from: str = ""  # a dedicated number on the Pingram account; empty = Pingram's default
    # After-call emails through Pingram (needs PINGRAM_API_KEY): booking confirmation, survey thank-you
    booking_email_enabled: bool = True
    survey_email_enabled: bool = True
    # Off: Pingram can't text Kenyan numbers (live test 2026-11-29, error 21612). SMS requests are skipped.
    followup_sms_enabled: bool = False

    @property
    def sip_enabled(self) -> bool:
        return bool(self.sip_username and self.sip_domain and self.sip_ws_url)

    @property
    def webhook_url(self) -> str:
        return self.backend_url.rstrip("/") + "/api/v1/voice/webhooks"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
