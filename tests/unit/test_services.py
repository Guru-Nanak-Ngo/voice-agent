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


@pytest.mark.parametrize("language", [Language.EN, Language.SW, None])
def test_default_v4_turbo_speaks_every_language(language):
    assert tts_model_for(_settings(), language) == "eleven_v4_turbo"
    assert isinstance(build_tts(_settings(), language), ElevenLabsDialogueTTSService)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (Language.EN, "eleven_flash_v2_5"),
        (Language.SW, "eleven_v4_turbo"),  # flash has no Swahili
        (None, "eleven_v4_turbo"),  # caller might switch to Swahili
    ],
)
def test_flash_model_falls_back_for_swahili(language, expected):
    s = _settings(elevenlabs_tts_model="eleven_flash_v2_5")
    assert tts_model_for(s, language) == expected
    cls = ElevenLabsTTSService if expected == "eleven_flash_v2_5" else ElevenLabsDialogueTTSService
    assert isinstance(build_tts(s, language), cls)


def test_stt_is_elevenlabs_scribe_realtime():
    assert isinstance(build_stt(_settings(), Language.SW), ElevenLabsRealtimeSTTService)
    assert isinstance(build_stt(_settings(), None), ElevenLabsRealtimeSTTService)


def test_vinita_voice_is_the_default():
    s = Settings(agent_api_key="k", voice_webhook_secret="w", _env_file=None)
    assert s.agent_name == "Vinita"
    assert s.elevenlabs_voice_id == "c2o6EMV8s1tFM7gcj0mI"
    assert build_tts(s.model_copy(update={}), Language.SW)._settings.voice == "c2o6EMV8s1tFM7gcj0mI"


def test_llm_and_triage_are_gemini():
    from pipecat.services.google.llm import GoogleLLMService

    from voice_agent.pipeline.services import build_llm, build_triage
    from voice_agent.safety.triage import GeminiTriage

    s = _settings(google_api_key="g")
    llm = build_llm(s)
    assert isinstance(llm, GoogleLLMService) and llm._settings.model == "gemini-3.5-flash-lite"
    assert isinstance(build_triage(s), GeminiTriage)
    assert build_triage(_settings(triage_enabled=False)) is None


@pytest.mark.parametrize(
    ("language", "primary", "secondary"),
    [(None, "swa", ["eng"]), (Language.SW, "swa", ["eng"]), (Language.EN, "eng", ["swa"])],
)
def test_stt_only_considers_english_and_kiswahili(language, primary, secondary):
    stt = build_stt(_settings(), language)
    assert (stt._settings.language, stt._settings.secondary_languages) == (primary, secondary)


def test_stt_default_language_is_configurable():
    stt = build_stt(_settings(stt_default_language="en"), None)
    assert (stt._settings.language, stt._settings.secondary_languages) == ("eng", ["swa"])


def test_vad_keeps_pipecat_timing():
    from voice_agent.pipeline.services import vad_params

    p = vad_params(_settings())
    assert p.stop_secs == 0.2 and p.min_volume == 0.6  # Pipecat's turn logic assumes 0.2


def test_turn_taking_is_phone_tuned():
    from pipecat.services.elevenlabs.stt import CommitStrategy
    from pipecat.turns.user_start.min_words_user_turn_start_strategy import MinWordsUserTurnStartStrategy
    from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import SpeechTimeoutUserTurnStopStrategy

    from voice_agent.pipeline.services import turn_strategies

    t = turn_strategies(_settings())
    assert isinstance(t.start[0], MinWordsUserTurnStartStrategy) and t.start[0]._min_words == 3
    assert isinstance(t.stop[0], SpeechTimeoutUserTurnStopStrategy)
    stt = build_stt(_settings(), Language.SW)
    assert stt._settings.vad_silence_threshold_secs == 0.8
    assert stt._commit_strategy == CommitStrategy.VAD


def test_goodbye_matches_who_placed_the_call():
    from voice_agent.pipeline.bot import goodbye

    assert goodbye("inbound", "en").startswith("Thank you for calling")
    assert goodbye("outbound", "en").startswith("Thank you for your time")
    assert goodbye("outbound", "sw").startswith("Asante kwa muda wako") and goodbye("outbound", None).endswith(
        "Hospital."
    )
