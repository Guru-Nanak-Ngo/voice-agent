"""LLM emergency triage: is the caller describing a situation that needs emergency care now?

Runs on every final patient utterance, in parallel with the conversation (it never delays Vinita's
reply). No keyword lists: Gemini judges meaning, in English, Kiswahili or Sheng, from the recent
conversation. The conversation LLM also has a ``report_emergency`` tool, so a triage outage
leaves one safety net in place.
"""

import asyncio
from typing import Literal, Protocol

from google import genai
from google.genai import types
from loguru import logger
from pydantic import BaseModel, Field

# Patients describe injuries, self-harm and violence; default Gemini filters could block exactly
# the calls that matter most. Only block clearly high-harm content.
MEDICAL_SAFETY_SETTINGS = [
    types.SafetySetting(category=c, threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH)
    for c in (
        types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
        types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
    )
]

Category = Literal[
    "none", "cardiac", "breathing", "bleeding", "neurological", "self_harm", "poisoning",
    "allergic_reaction", "injury", "pregnancy", "child", "other",
]  # fmt: skip


class TriageResult(BaseModel):
    emergency: bool = Field(description="True only if someone needs emergency care right now.")
    category: Category
    confidence: float = Field(ge=0, le=1, description="How sure you are about `emergency`.")
    reason: str = Field(description="One short sentence for hospital staff, in English.")


SYSTEM_INSTRUCTION = """\
You are the emergency triage check for Guru Nanak Hospital in Nairobi, Kenya. You read the latest part
of a phone call between the hospital's voice assistant and a caller (a patient or someone calling for
them). Callers speak English, Kiswahili or Sheng, often mixed. Transcripts come from speech recognition
and may contain errors.

Decide whether someone needs emergency care NOW: a current, time-critical threat to life or limb that
should not wait for a booked appointment. Examples: chest pain or pressure, trouble breathing, choking,
heavy or uncontrolled bleeding, unconsciousness or fainting, stroke signs (face drooping, weakness on
one side, slurred speech), seizures or convulsions, severe allergic reaction, poisoning or overdose,
suicidal intent or self-harm, serious injury or accident, pregnancy emergencies (heavy bleeding,
severe pain, convulsions), a very sick or unresponsive child.

Not an emergency: routine symptoms suitable for an appointment, something that happened in the past and
is resolved, questions about medicines or results, feedback about a past visit, hypotheticals, or a
condition mentioned only as a reason for a routine booking ("I want to see the heart doctor for my
check-up").

Judge the meaning, not single words ("my chest X-ray results" is not chest pain). When a situation is
plausibly acute and you are unsure, set emergency to true with a lower confidence: a false alarm costs
a transfer to staff, a miss can cost a life."""


class Triage(Protocol):
    async def assess(self, recent_turns: list[tuple[str, str]]) -> TriageResult | None: ...


def _render(recent_turns: list[tuple[str, str]]) -> str:
    lines = [f"{'Caller' if role == 'patient' else 'Assistant'}: {text}" for role, text in recent_turns]
    return "Latest part of the call (most recent last):\n" + "\n".join(lines)


class GeminiTriage:
    def __init__(self, *, api_key: str, model: str, timeout_secs: float = 4.0, client: genai.Client | None = None):
        self._client = client or genai.Client(api_key=api_key)
        self._model = model
        self._timeout = timeout_secs
        self._config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=TriageResult,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
            safety_settings=MEDICAL_SAFETY_SETTINGS,
        )

    async def assess(self, recent_turns: list[tuple[str, str]]) -> TriageResult | None:
        """Classify the recent turns. None means "no verdict" (error/timeout): the caller decides."""
        try:
            resp = await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=self._model, contents=_render(recent_turns), config=self._config
                ),
                timeout=self._timeout,
            )
        except Exception as exc:  # network, quota, timeout: never break the call over triage
            logger.warning(f"triage unavailable: {exc!r}")
            return None

        if resp.prompt_feedback and resp.prompt_feedback.block_reason:
            # Gemini refused even to read it: almost always self-harm or violence. Treat as emergency.
            return TriageResult(
                emergency=True, category="other", confidence=0.6,
                reason=f"Triage input blocked by Gemini safety filter ({resp.prompt_feedback.block_reason}).",
            )  # fmt: skip
        if isinstance(resp.parsed, TriageResult):
            return resp.parsed
        logger.warning(f"triage returned no parseable result: {resp.text!r:.200}")
        return None
