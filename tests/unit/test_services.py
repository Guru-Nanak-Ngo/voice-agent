"""Speech service selection (ElevenLabs). Builds real Pipecat objects; no network."""

import pytest
from pipecat.services.elevenlabs.dialogue.tts import ElevenLabsDialogueTTSService
from pipecat.services.elevenlabs.stt import ElevenLabsRealtimeSTTService
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

from voice_agent.config import Settings
from voice_agent.pipeline.services import build_stt, build_tts, tts_model_for
from voice_agent.sessions.models import Language


def _settings(**kw) -> Settings:
    return Settings(
        agent_api_key="k",
        voice_webhook_secret="w",
        elevenlabs_api_key="xi",
        elevenlabs_voice_id="voice123",
        _env_file=None,
        **kw,
    )


@pytest.mark.parametrize("language", [Language.EN, Language.HI, Language.PA, None])
def test_default_v4_turbo_speaks_every_language(language):
    assert tts_model_for(_settings(), language) == "eleven_v4_turbo"
    assert isinstance(build_tts(_settings(), language), ElevenLabsDialogueTTSService)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (Language.EN, "eleven_flash_v2_5"),
        (Language.HI, "eleven_flash_v2_5"),
        (Language.PA, "eleven_v4_turbo"),  # flash has no Punjabi
        (None, "eleven_v4_turbo"),  # caller might switch to Punjabi
    ],
)
def test_flash_model_falls_back_for_punjabi(language, expected):
    s = _settings(elevenlabs_tts_model="eleven_flash_v2_5")
    assert tts_model_for(s, language) == expected
    cls = ElevenLabsTTSService if expected == "eleven_flash_v2_5" else ElevenLabsDialogueTTSService
    assert isinstance(build_tts(s, language), cls)


def test_stt_is_elevenlabs_scribe_realtime():
    assert isinstance(build_stt(_settings(), Language.PA), ElevenLabsRealtimeSTTService)
    assert isinstance(build_stt(_settings(), None), ElevenLabsRealtimeSTTService)


def test_vinita_voice_is_the_default():
    s = Settings(agent_api_key="k", voice_webhook_secret="w", _env_file=None)
    assert s.agent_name == "Vinita"
    assert s.elevenlabs_voice_id == "c2o6EMV8s1tFM7gcj0mI"
    assert build_tts(s.model_copy(update={}), Language.HI)._settings.voice == "c2o6EMV8s1tFM7gcj0mI"
