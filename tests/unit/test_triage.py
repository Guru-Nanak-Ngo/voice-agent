"""Emergency triage logic, with a fake Gemini client (no network)."""

import asyncio
from types import SimpleNamespace

from pipecat.processors.aggregators.llm_context import LLMContext

from voice_agent.backend.mock import MockBackend
from voice_agent.flows.context import CallContext
from voice_agent.pipeline.processors import EmergencyTriage
from voice_agent.safety.triage import GeminiTriage, TriageResult

from conftest import RecordingEvents, make_session

CHEST_PAIN = TriageResult(emergency=True, category="cardiac", confidence=0.9, reason="Ongoing chest pain.")
ROUTINE = TriageResult(emergency=False, category="none", confidence=0.95, reason="Routine booking.")


class FakeModels:
    def __init__(self, response=None, exc=None, delay=0.0):
        self.response, self.exc, self.delay, self.calls = response, exc, delay, []

    async def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return self.response


def _client(models):
    return SimpleNamespace(aio=SimpleNamespace(models=models))


def _response(parsed=None, block_reason=None):
    feedback = SimpleNamespace(block_reason=block_reason) if block_reason else None
    return SimpleNamespace(parsed=parsed, prompt_feedback=feedback, text="")


async def test_returns_parsed_verdict_and_sends_conversation_context():
    models = FakeModels(_response(CHEST_PAIN))
    triage = GeminiTriage(api_key="k", model="gemini-test", client=_client(models))
    result = await triage.assess([("agent", "How are you feeling?"), ("patient", "Kifua kinaniuma sana sasa hivi")])
    assert result == CHEST_PAIN
    call = models.calls[0]
    assert call["model"] == "gemini-test"
    assert "Assistant: How are you feeling?" in call["contents"] and "Caller: Kifua" in call["contents"]
    assert call["config"].response_schema is TriageResult
    assert call["config"].response_mime_type == "application/json"


async def test_errors_and_timeouts_give_no_verdict():
    triage = GeminiTriage(api_key="k", model="m", client=_client(FakeModels(exc=RuntimeError("quota"))))
    assert await triage.assess([("patient", "hello")]) is None
    slow = GeminiTriage(
        api_key="k", model="m", timeout_secs=0.01, client=_client(FakeModels(_response(ROUTINE), delay=1))
    )
    assert await slow.assess([("patient", "hello")]) is None


async def test_safety_block_is_treated_as_emergency():
    triage = GeminiTriage(api_key="k", model="m", client=_client(FakeModels(_response(block_reason="SAFETY"))))
    result = await triage.assess([("patient", "...")])
    assert result.emergency and "blocked" in result.reason


class FakeTriage:
    def __init__(self, result):
        self.result, self.seen = result, []

    async def assess(self, turns):
        self.seen.append(turns)
        return self.result


def _processor(result, min_confidence=0.5):
    ctx = CallContext(session=make_session(), backend=MockBackend(), events=RecordingEvents())
    fired = []

    async def on_emergency(r):
        ctx.emergency = True
        fired.append(r)

    context = LLMContext()
    context.add_message({"role": "assistant", "content": "Habari, mimi ni Vinita."})
    proc = EmergencyTriage(ctx, FakeTriage(result), context, on_emergency, min_confidence=min_confidence)
    return proc, ctx, fired


async def test_confident_emergency_fires_once():
    proc, ctx, fired = _processor(CHEST_PAIN)
    await proc.check([("patient", "chest pain")])
    await proc.check([("patient", "still chest pain")])
    assert fired == [CHEST_PAIN] and ctx.emergency


async def test_routine_or_low_confidence_does_not_fire():
    proc, _, fired = _processor(ROUTINE)
    await proc.check([("patient", "I want to book")])
    low = CHEST_PAIN.model_copy(update={"confidence": 0.3})
    proc2, _, fired2 = _processor(low, min_confidence=0.5)
    await proc2.check([("patient", "my chest is a bit tight sometimes")])
    assert fired == [] and fired2 == []


async def test_recent_turns_include_agent_context():
    proc, _, _ = _processor(ROUTINE)
    assert proc._recent_turns() == [("agent", "Habari, mimi ni Vinita.")]


async def test_recent_turns_skip_provider_specific_context_entries():
    """Gemini puts LLMSpecificMessage thought signatures in the context; triage must not crash on them."""
    from pipecat.processors.aggregators.llm_context import LLMSpecificMessage

    proc, _, fired = _processor(CHEST_PAIN)
    proc._context.add_message(
        LLMSpecificMessage(llm="google", message={"type": "thought_signature", "signature": b"x"})
    )
    proc._context.add_message({"role": "user", "content": "kifua kinauma"})
    assert proc._recent_turns() == [("agent", "Habari, mimi ni Vinita."), ("patient", "kifua kinauma")]
