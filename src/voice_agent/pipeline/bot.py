"""One Pipecat pipeline per phone call.

provider WS → serializer → STT → emergency guard → user ctx → LLM (Flows) → TTS → serializer → provider WS
"""

import asyncio

from fastapi import WebSocket
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.flows import FlowManager
from pipecat.frames.frames import EndFrame, Frame, TranscriptionFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport

from voice_agent.config import Settings
from voice_agent.flows.booking import create_booking_flow
from voice_agent.flows.common import global_functions, request_transfer
from voice_agent.flows.context import CallContext
from voice_agent.flows.survey import create_survey_flow
from voice_agent.pipeline.services import build_llm, build_stt, build_tts
from voice_agent.safety.emergency import EMERGENCY_MESSAGE, detect_emergency
from voice_agent.sessions.models import Outcome, Provider, Purpose, TranscriptLine

PHONE_SAMPLE_RATE = 8000
GOODBYE = {
    "en": "Thank you for calling Guru Nanak Hospital. Goodbye.",
    "hi": "गुरु नानक अस्पताल को कॉल करने के लिए धन्यवाद। नमस्ते।",
    "pa": "ਗੁਰੂ ਨਾਨਕ ਹਸਪਤਾਲ ਨੂੰ ਕਾਲ ਕਰਨ ਲਈ ਧੰਨਵਾਦ। ਸਤ ਸ੍ਰੀ ਅਕਾਲ।",
}


def make_serializer(provider: str, call_data):
    """Build the provider serializer. auto_hang_up is off: the backend owns the call (docs/architecture.md)."""
    if provider == Provider.TWILIO:
        from pipecat.serializers.twilio import TwilioFrameSerializer

        return TwilioFrameSerializer(
            stream_sid=call_data["stream_id"],
            call_sid=call_data["call_id"],
            params=TwilioFrameSerializer.InputParams(auto_hang_up=False),
        )
    if provider == Provider.PLIVO:
        from pipecat.serializers.plivo import PlivoFrameSerializer

        return PlivoFrameSerializer(
            stream_id=call_data["stream_id"],
            call_id=call_data["call_id"],
            params=PlivoFrameSerializer.InputParams(auto_hang_up=False),
        )
    if provider == Provider.TELNYX:
        from pipecat.serializers.telnyx import TelnyxFrameSerializer

        return TelnyxFrameSerializer(
            stream_id=call_data["stream_id"],
            call_control_id=call_data["call_id"],
            outbound_encoding=call_data["outbound_encoding"],
            inbound_encoding="PCMU",
            params=TelnyxFrameSerializer.InputParams(auto_hang_up=False),
        )
    if provider == Provider.EXOTEL:
        from pipecat.serializers.exotel import ExotelFrameSerializer

        return ExotelFrameSerializer(stream_sid=call_data["stream_id"], call_sid=call_data["call_id"])
    raise ValueError(f"Unsupported provider {provider}")


class EmergencyGuard(FrameProcessor):
    """Keyword backstop: on a red-flag phrase, speak emergency advice, request transfer, end the call."""

    def __init__(self, ctx: CallContext):
        super().__init__()
        self._ctx, self._fired = ctx, False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self._ctx.session.transcript.append(TranscriptLine(role="patient", text=frame.text))
            phrase = None if self._fired else detect_emergency(frame.text)
            if phrase:
                self._fired = True
                logger.warning(f"{self._ctx.session.id}: emergency keyword '{phrase}'")
                await self.push_frame(TTSSpeakFrame(EMERGENCY_MESSAGE.get(self._ctx.lang, EMERGENCY_MESSAGE["en"])))
                await request_transfer(self._ctx, "emergency", f"Keyword detected: {phrase}", "emergency_desk")
                await self.push_frame(EndFrame())
                return
        await self.push_frame(frame, direction)


async def run_call(websocket: WebSocket, call_data, ctx: CallContext, settings: Settings) -> None:
    session = ctx.session
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=make_serializer(session.request.provider, call_data),
        ),
    )
    stt, tts, llm = build_stt(settings, session.language), build_tts(settings, session.language), build_llm(settings)
    context = LLMContext()
    aggregators = LLMContextAggregatorPair(
        context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer())
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            EmergencyGuard(ctx),
            aggregators.user(),
            llm,
            tts,
            transport.output(),
            aggregators.assistant(),
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(audio_in_sample_rate=PHONE_SAMPLE_RATE, audio_out_sample_rate=PHONE_SAMPLE_RATE),
        idle_timeout_secs=60,
        conversation_id=session.id,
    )
    flow_manager = FlowManager(
        llm=llm, context_aggregator=aggregators, worker=worker, transport=transport, global_functions=global_functions()
    )
    flow_manager.state["ctx"] = ctx

    @transport.event_handler("on_client_connected")
    async def _connected(_transport, _client):
        if session.request.purpose is Purpose.SURVEY:
            appointment = await ctx.backend.get_appointment(session.request.appointment_id or "")
            await flow_manager.initialize(create_survey_flow(ctx, appointment))
        else:
            await flow_manager.initialize(await create_booking_flow(ctx))

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(_transport, _client):
        if ctx.outcome is None:
            ctx.outcome = Outcome.CALLER_HUNG_UP
        await worker.cancel()

    async def _watch_hangup():
        await session.hangup_requested.wait()
        await worker.queue_frames([TTSSpeakFrame(GOODBYE.get(ctx.lang, GOODBYE["en"])), EndFrame()])

    watcher = asyncio.create_task(_watch_hangup())
    try:
        await PipelineRunner(handle_sigint=False).run(worker)
    finally:
        watcher.cancel()
        for msg in context.get_messages():
            if msg.get("role") == "assistant" and isinstance(msg.get("content"), str):
                session.transcript.append(TranscriptLine(role="agent", text=msg["content"]))
