"""STT / TTS / LLM factory. Speech is ElevenLabs (see docs/research.md §4)."""

from loguru import logger
from pipecat.transcriptions.language import Language as PipecatLanguage

from voice_agent.config import Settings
from voice_agent.sessions.models import Language

PIPECAT_LANGUAGE = {
    Language.EN: PipecatLanguage.EN,
    Language.HI: PipecatLanguage.HI,
    Language.PA: PipecatLanguage.PA,
}

# ElevenLabs model families. v3/v4 are served by the Text-to-Dialogue WebSocket
# (ElevenLabsDialogueTTSService); v2.x by the multi-stream WebSocket (ElevenLabsTTSService).
DIALOGUE_MODEL_PREFIXES = ("eleven_v3", "eleven_v4")
# v2.x models (flash/turbo) cannot speak Punjabi; v3/v4 can.
FALLBACK_TTS_MODEL = "eleven_v4_turbo"


def _given(**kw):
    """Drop None values so service defaults apply."""
    return {k: v for k, v in kw.items() if v is not None}


def tts_model_for(settings: Settings, language: Language | None) -> str:
    """Pick the TTS model: the configured one, unless it cannot speak this call's language.

    Unknown language counts as "might be Punjabi" because the caller can switch mid-call.
    """
    model = settings.elevenlabs_tts_model
    if not model.startswith(DIALOGUE_MODEL_PREFIXES) and language in (Language.PA, None):
        logger.info(f"TTS model {model} has no Punjabi; using {FALLBACK_TTS_MODEL} for this call")
        return FALLBACK_TTS_MODEL
    return model


def build_stt(settings: Settings, language: Language | None):
    from pipecat.services.elevenlabs.stt import ElevenLabsRealtimeSTTService

    # Scribe v2 Realtime: English, Hindi, Punjabi. Unknown language → auto-detect per utterance.
    # Commit strategy stays MANUAL so turns follow our Silero VAD.
    return ElevenLabsRealtimeSTTService(
        api_key=settings.elevenlabs_api_key.get_secret_value(),
        include_language_detection=language is None,
        settings=ElevenLabsRealtimeSTTService.Settings(
            model=settings.elevenlabs_stt_model, **_given(language=PIPECAT_LANGUAGE.get(language))
        ),
    )


def build_tts(settings: Settings, language: Language | None):
    model = tts_model_for(settings, language)
    common = _given(voice=settings.elevenlabs_voice_id or None, language=PIPECAT_LANGUAGE.get(language))
    api_key = settings.elevenlabs_api_key.get_secret_value()

    if model.startswith(DIALOGUE_MODEL_PREFIXES):
        from pipecat.services.elevenlabs.dialogue.tts import ElevenLabsDialogueTTSService

        return ElevenLabsDialogueTTSService(
            api_key=api_key, settings=ElevenLabsDialogueTTSService.Settings(model=model, **common)
        )

    from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

    return ElevenLabsTTSService(api_key=api_key, settings=ElevenLabsTTSService.Settings(model=model, **common))


def build_llm(settings: Settings):
    if settings.llm_provider == "anthropic":
        from pipecat.services.anthropic.llm import AnthropicLLMService

        return AnthropicLLMService(
            api_key=settings.anthropic_api_key.get_secret_value(),
            settings=AnthropicLLMService.Settings(**_given(model=settings.llm_model)),
        )

    from pipecat.services.openai.llm import OpenAILLMService

    return OpenAILLMService(
        api_key=settings.openai_api_key.get_secret_value(),
        settings=OpenAILLMService.Settings(**_given(model=settings.llm_model)),
    )
