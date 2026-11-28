"""STT / TTS / LLM factory. Speech is ElevenLabs, the LLM is Gemini (see docs/research.md)."""

from loguru import logger
from pipecat.transcriptions.language import Language as PipecatLanguage

from voice_agent.config import Settings
from voice_agent.safety.triage import MEDICAL_SAFETY_SETTINGS, GeminiTriage
from voice_agent.sessions.models import Language

PIPECAT_LANGUAGE = {
    Language.EN: PipecatLanguage.EN,
    Language.SW: PipecatLanguage.SW,
}

# ElevenLabs model families. v3/v4 are served by the Text-to-Dialogue WebSocket
# (ElevenLabsDialogueTTSService); v2.x by the multi-stream WebSocket (ElevenLabsTTSService).
DIALOGUE_MODEL_PREFIXES = ("eleven_v3", "eleven_v4")
# v2.x models (flash/turbo) cannot speak Swahili; v3/v4 can.
FALLBACK_TTS_MODEL = "eleven_v4_turbo"


def _given(**kw):
    """Drop None values so service defaults apply."""
    return {k: v for k, v in kw.items() if v is not None}


def tts_model_for(settings: Settings, language: Language | None) -> str:
    """Pick the TTS model: the configured one, unless it cannot speak this call's language.

    Unknown language counts as "might be Swahili" because the caller can switch mid-call.
    """
    model = settings.elevenlabs_tts_model
    if not model.startswith(DIALOGUE_MODEL_PREFIXES) and language in (Language.SW, None):
        logger.info(f"TTS model {model} has no Swahili; using {FALLBACK_TTS_MODEL} for this call")
        return FALLBACK_TTS_MODEL
    return model


# ISO-639-3 codes Scribe accepts for its primary / secondary languages.
SCRIBE_CODES = {Language.EN: "eng", Language.SW: "swa"}


def build_stt(settings: Settings, language: Language | None):
    from pipecat.services.elevenlabs.stt import ElevenLabsRealtimeSTTService

    # Never let Scribe guess among all languages: on quiet 8 kHz phone audio, open auto-detection heard
    # Kiswahili as Ukrainian/Serbian (2026-11-29). Primary = the call's language (or STT_DEFAULT_LANGUAGE);
    # the other Kenyan language stays allowed as secondary, because callers code-switch.
    primary = language or Language(settings.stt_default_language)
    secondary = [code for lang, code in SCRIBE_CODES.items() if lang is not primary]
    return ElevenLabsRealtimeSTTService(
        api_key=settings.elevenlabs_api_key.get_secret_value(),
        include_language_detection=True,
        settings=ElevenLabsRealtimeSTTService.Settings(
            model=settings.elevenlabs_stt_model, language=PIPECAT_LANGUAGE[primary], secondary_languages=secondary
        ),
    )


def vad_params(settings: Settings):
    """Voice-activity detection tuned for phone calls.

    Each detected pause commits a transcript to Scribe. Pipecat's default 0.2 s pause chopped phone speech
    into fragments ("Vina langu." / "12:00."), and Kiswahili dates and numbers lost their context.
    """
    from pipecat.audio.vad.vad_analyzer import VADParams

    return VADParams(stop_secs=settings.vad_stop_secs, min_volume=settings.vad_min_volume)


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
    """Vinita's conversation model: Gemini via Pipecat (lowest thinking level, for phone-call latency)."""
    from pipecat.services.google.llm import GoogleLLMService

    return GoogleLLMService(
        api_key=settings.google_api_key.get_secret_value(),
        settings=GoogleLLMService.Settings(model=settings.llm_model, safety_settings=MEDICAL_SAFETY_SETTINGS),
    )


def build_triage(settings: Settings) -> GeminiTriage | None:
    """The emergency triage check (Gemini, structured output). None when disabled."""
    if not settings.triage_enabled:
        return None
    return GeminiTriage(
        api_key=settings.google_api_key.get_secret_value(),
        model=settings.triage_model,
        timeout_secs=settings.triage_timeout_secs,
    )
