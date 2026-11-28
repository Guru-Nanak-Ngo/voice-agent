"""Custom Pipecat processors."""

from collections.abc import Awaitable, Callable

import numpy as np
from loguru import logger
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    Frame,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSTextFrame,
)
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
            if not isinstance(msg, dict):  # provider-specific entries, e.g. Gemini thought signatures
                continue
            role, content = msg.get("role"), msg.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                turns.append(("patient" if role == "user" else "agent", content))
        return turns[-CONTEXT_TURNS:]

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            self._ctx.session.transcript.append(TranscriptLine(role="patient", text=frame.text))
            self._ctx.caller_turns += 1
            if self._triage and not self._ctx.emergency:
                self.create_task(self.check([*self._recent_turns(), ("patient", frame.text)]), name="triage")
        await self.push_frame(frame, direction)

    async def check(self, turns: list[tuple[str, str]]) -> TriageResult | None:
        assert self._triage
        result = await self._triage.assess(turns)
        if result is None or self._ctx.emergency:
            return result
        if self._ctx.console:
            self._ctx.console.publish(
                self._ctx.session.id,
                "triage",
                emergency=result.emergency,
                category=result.category,
                confidence=result.confidence,
                reason=result.reason,
                utterance=turns[-1][1],
            )
        if result.emergency and result.confidence >= self._min_confidence:
            logger.warning(
                f"{self._ctx.session.id}: triage emergency {result.category} ({result.confidence:.2f}): {result.reason}"
            )
            await self._on_emergency(result)
        return result


class ConsoleTap(FrameProcessor):
    """Publishes what passes this point to the developer console. Observes only: frames go through unchanged.

    side="in"  (after STT): the patient's interim and final transcripts.
    side="out" (after TTS): what Vinita actually speaks, and her tool calls with arguments and results.
    """

    def __init__(self, ctx: CallContext, *, side: str):
        super().__init__()
        self._ctx, self._side = ctx, side
        self._seen_calls: set[str] = set()
        self._seen_results: set[str] = set()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        bus, sid = self._ctx.console, self._ctx.session.id
        if bus is not None:
            if self._side == "in":
                if isinstance(frame, InterimTranscriptionFrame):
                    bus.publish(sid, "patient.interim", text=frame.text)
                elif isinstance(frame, TranscriptionFrame):
                    bus.publish(sid, "patient.final", text=frame.text, language=frame.language)
            else:
                if isinstance(frame, TTSTextFrame) and direction is FrameDirection.DOWNSTREAM:
                    bus.publish(sid, "agent.text", text=frame.text)
                elif isinstance(frame, BotStoppedSpeakingFrame):
                    bus.publish(sid, "agent.stopped")
                elif isinstance(frame, FunctionCallInProgressFrame) and frame.tool_call_id not in self._seen_calls:
                    self._seen_calls.add(frame.tool_call_id)
                    bus.publish(
                        sid, "tool.call", id=frame.tool_call_id, name=frame.function_name, arguments=frame.arguments
                    )
                elif isinstance(frame, FunctionCallResultFrame) and frame.tool_call_id not in self._seen_results:
                    self._seen_results.add(frame.tool_call_id)
                    bus.publish(
                        sid,
                        "tool.result",
                        id=frame.tool_call_id,
                        name=frame.function_name,
                        result=frame.result,
                        error=frame.error,
                    )
        await self.push_frame(frame, direction)


LEVEL_WINDOW_SECS = 0.08  # one voice-level sample per 80 ms of audio


class AudioLevelTap(FrameProcessor):
    """Publishes voice loudness (0..1) for the console soundwaves. Observes only.

    side="caller": audio coming in from the call. side="agent": Vinita's TTS audio. Levels are measured
    per 80 ms of *audio* (not wall time): TTS arrives in bursts faster than real time, and the console
    replays the levels at real speed so the wave matches what the caller hears.
    """

    def __init__(self, ctx: CallContext, *, side: str):
        super().__init__()
        self._ctx, self._side = ctx, side
        self._frame_type = InputAudioRawFrame if side == "caller" else TTSAudioRawFrame
        self._acc: list[np.ndarray] = []
        self._acc_samples = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if self._ctx.console is not None and isinstance(frame, self._frame_type) and frame.audio:
            samples = np.frombuffer(frame.audio, dtype=np.int16)
            self._acc.append(samples)
            self._acc_samples += len(samples) // max(1, frame.num_channels)
            window = int(frame.sample_rate * LEVEL_WINDOW_SECS)
            if self._acc_samples >= window:
                chunk = np.concatenate(self._acc).astype(np.float32) / 32768.0
                level = float(min(1.0, np.sqrt(np.mean(chunk**2)) * 4))  # RMS, scaled so speech reaches ~0.5-1
                self._ctx.console.publish(
                    self._ctx.session.id,
                    "audio.level",
                    ephemeral=True,
                    side=self._side,
                    level=round(level, 3),
                    secs=round(self._acc_samples / frame.sample_rate, 3),
                )
                self._acc, self._acc_samples = [], 0
        await self.push_frame(frame, direction)
