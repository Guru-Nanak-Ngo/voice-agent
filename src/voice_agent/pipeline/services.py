"""STT / TTS / LLM factory, selected by config (see .env.example)."""

from pipecat.transcriptions.language import Language as PipecatLanguage

from voice_agent.config import Settings
from voice_agent.sessions.models import Language

PIPECAT_LANGUAGE = {
    Language.EN: PipecatLanguage.EN_IN,
    Language.HI: PipecatLanguage.HI_IN,
    Language.PA: PipecatLanguage.PA_IN,
}


def _given(**kw):
    """Drop None values so service defaults apply."""
    return {k: v for k, v in kw.items() if v is not None}


def build_stt(settings: Settings, language: Language | None):
    if settings.stt_provider == "soniox":
        from pipecat.services.soniox.stt import SonioxSTTService

        return SonioxSTTService(api_key=settings.soniox_api_key.get_secret_value())

    from pipecat.services.sarvam.stt import SarvamSTTService

    # "codemix" handles Hinglish / Punjabi-English switching; no language → auto-detect.
    return SarvamSTTService(
        api_key=settings.sarvam_api_key.get_secret_value(),
        mode="codemix",
        settings=SarvamSTTService.Settings(**_given(language=PIPECAT_LANGUAGE.get(language))),
    )


def build_tts(settings: Settings, language: Language | None):
    from pipecat.services.sarvam.tts import SarvamTTSService

    return SarvamTTSService(
        api_key=settings.sarvam_api_key.get_secret_value(),
        settings=SarvamTTSService.Settings(language=PIPECAT_LANGUAGE[language or Language.EN]),
    )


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
