"""One Pipecat pipeline per phone call.

call audio (SIP/WebRTC) → STT → emergency triage (LLM, async) → user ctx → LLM (Flows) → TTS → call audio
"""

import asyncio

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.flows import FlowManager
from pipecat.frames.frames import EndFrame, InterruptionFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.transports.base_transport import BaseTransport

from voice_agent.config import Settings
from voice_agent.flows.booking import create_booking_flow
from voice_agent.flows.common import emergency_node, global_functions, start_emergency
from voice_agent.flows.context import CallContext
from voice_agent.flows.survey import create_survey_flow
from voice_agent.pipeline.processors import AudioLevelTap, ConsoleTap, EmergencyTriage
from voice_agent.pipeline.services import (
    build_llm,
    build_stt,
    build_triage,
    build_tts,
    turn_strategies,
    vad_params,
)
from voice_agent.safety.triage import TriageResult
from voice_agent.sessions.models import Outcome, Purpose, TranscriptLine

GOODBYE = {  # by direction: the caller rang us, or Vinita rang them (live test 2026-11-29)
    "inbound": {
        "en": "Thank you for calling Guru Nanak Hospital. Goodbye.",
        "sw": "Asante kwa kupiga simu Hospitali ya Guru Nanak. Kwaheri.",
    },
    "outbound": {
        "en": "Thank you for your time. Goodbye from Guru Nanak Hospital.",
        "sw": "Asante kwa muda wako. Kwaheri kutoka Hospitali ya Guru Nanak.",
    },
}


def goodbye(direction: str, lang: str | None) -> str:
    texts = GOODBYE.get(direction, GOODBYE["inbound"])
    return texts.get(lang or "en", texts["en"])


async def run_call(transport: BaseTransport, ctx: CallContext, settings: Settings, *, sample_rate: int) -> None:
    """Run Vinita's conversation on an already-connected call transport (SIP/WebRTC today)."""
    session = ctx.session
    stt, tts, llm = build_stt(settings, session.language), build_tts(settings, session.language), build_llm(settings)
    context = LLMContext()
    aggregators = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=vad_params(settings)),
            user_turn_strategies=turn_strategies(settings),
        ),
    )

    async def _on_emergency(result: TriageResult) -> None:
        if await start_emergency(ctx, f"{result.category}: {result.reason}"):
            await flow_manager.set_node_from_config(emergency_node(result.reason))

    triage = EmergencyTriage(
        ctx, build_triage(settings), context, _on_emergency, min_confidence=settings.triage_min_confidence
    )

    pipeline = Pipeline(
        [
            transport.input(),
            AudioLevelTap(ctx, side="caller"),
            stt,
            ConsoleTap(ctx, side="in"),
            triage,
            aggregators.user(),
            llm,
            tts,
            ConsoleTap(ctx, side="out"),
            AudioLevelTap(ctx, side="agent"),
            transport.output(),
            aggregators.assistant(),
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(audio_in_sample_rate=sample_rate, audio_out_sample_rate=sample_rate),
        idle_timeout_secs=60,
        conversation_id=session.id,
    )
    flow_manager = FlowManager(
        llm=llm, context_aggregator=aggregators, worker=worker, transport=transport, global_functions=global_functions()
    )
    flow_manager.state["ctx"] = ctx

    @flow_manager.event_handler("on_node_entered")
    async def _node_entered(_fm, entered):
        ctx.node_entry_turns = ctx.caller_turns  # answers must come after this step's question
        if ctx.console:
            ctx.console.publish(
                session.id, "flow.node", node=entered.node, previous=entered.previous_node, function=entered.function
            )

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
        ctx.outcome = ctx.outcome or Outcome.NO_ACTION  # ended by the backend/console, not by the caller
        # Stop mid-sentence (clears queued speech), then say goodbye and end.
        await worker.queue_frames(
            [InterruptionFrame(), TTSSpeakFrame(goodbye(session.request.direction.value, ctx.lang)), EndFrame()]
        )

    watcher = asyncio.create_task(_watch_hangup())
    try:
        await PipelineRunner(handle_sigint=False).run(worker)
    finally:
        watcher.cancel()
        for msg in context.get_messages():
            if not isinstance(msg, dict):  # provider-specific entries, e.g. Gemini thought signatures
                continue
            if msg.get("role") == "assistant" and isinstance(msg.get("content"), str):
                session.transcript.append(TranscriptLine(role="agent", text=msg["content"]))
