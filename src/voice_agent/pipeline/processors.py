"""Custom Pipecat processors."""

from collections.abc import Awaitable, Callable

from loguru import logger
from pipecat.frames.frames import Frame, TranscriptionFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from voice_agent.flows.context import CallContext
from voice_agent.safety.triage import Triage, TriageResult
from voice_agent.sessions.models import TranscriptLine

CONTEXT_TURNS = 6  # recent turns given to triage, besides the new utterance


class EmergencyTriage(FrameProcessor):
    """Sends every final patient utterance to the LLM triage check, without delaying the conversation.

    The frame is passed on immediately; the check runs as a background task. If it finds an emergency
    with enough confidence, ``on_emergency`` is called once.
    """

    def __init__(
        self,
        ctx: CallContext,
        triage: Triage | None,
        context: LLMContext,
        on_emergency: Callable[[TriageResult], Awaitable[None]],
        *,
        min_confidence: float,
    ):
        super().__init__()
        self._ctx, self._triage, self._context = ctx, triage, context
        self._on_emergency, self._min_confidence = on_emergency, min_confidence

    def _recent_turns(self) -> list[tuple[str, str]]:
        turns = []
        for msg in self._context.get_messages():
            role, content = msg.get("role"), msg.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                turns.append(("patient" if role == "user" else "agent", content))
        return turns[-CONTEXT_TURNS:]

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            self._ctx.session.transcript.append(TranscriptLine(role="patient", text=frame.text))
            if self._triage and not self._ctx.emergency:
                self.create_task(self.check([*self._recent_turns(), ("patient", frame.text)]), name="triage")
        await self.push_frame(frame, direction)

    async def check(self, turns: list[tuple[str, str]]) -> TriageResult | None:
        assert self._triage
        result = await self._triage.assess(turns)
        if result is None or self._ctx.emergency:
            return result
        if result.emergency and result.confidence >= self._min_confidence:
            logger.warning(
                f"{self._ctx.session.id}: triage emergency {result.category} ({result.confidence:.2f}): {result.reason}"
            )
            await self._on_emergency(result)
        return result
