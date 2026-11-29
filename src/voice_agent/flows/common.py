"""Nodes and functions shared by the booking and survey flows."""

import functools
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pipecat.flows import FlowArgs, FlowManager, FlowsFunctionSchema, NodeConfig

from voice_agent.flows.context import CallContext
from voice_agent.sessions.models import Outcome

Handler = Callable[[FlowArgs, FlowManager], Awaitable[tuple[Any, NodeConfig | None]]]

LANGUAGE_NAMES = {"en": "English", "sw": "Kiswahili"}
NAIROBI = ZoneInfo("Africa/Nairobi")


NOT_ANSWERED = (
    "The caller has not answered this step yet. Say what the step asks (for example, confirm what was just done), "
    "ask your question, then wait for the caller's reply before calling this function. Never answer for them."
)


def needs_caller_answer(handler: Handler) -> Handler:
    """Refuse a function that records the caller's answer unless the caller spoke since this step began.

    The LLM (flash-lite) sometimes answered its own question, e.g. calling anything_else(no) + end_call right
    after booking, so the caller never heard the confirmation (live call 2026-11-29). Prompt rules alone
    didn't stop it; this check does.
    """

    @functools.wraps(handler)
    async def guarded(args: FlowArgs, fm: FlowManager):
        ctx = ctx_of(fm)
        if ctx.caller_turns <= ctx.node_entry_turns:
            return {"error": NOT_ANSWERED}, None
        return await handler(args, fm)

    return guarded


def ctx_of(fm: FlowManager) -> CallContext:
    return fm.state["ctx"]


def fn(
    name: str, description: str, handler: Handler, properties: dict | None = None, required: list[str] | None = None
) -> FlowsFunctionSchema:
    return FlowsFunctionSchema(
        name=name,
        description=description,
        properties=properties or {},
        required=required or [],
        handler=handler,
    )


def task(text: str) -> list[dict]:
    return [{"role": "developer", "content": text}]


def role_message(ctx: CallContext, purpose_prompt: str) -> str:
    today = datetime.now(NAIROBI).strftime("%A %d %B %Y")
    return (
        f"You are {ctx.agent_name}, the voice assistant of Guru Nanak Hospital, speaking with a patient on the phone. "
        f"If asked your name, say {ctx.agent_name}. You are an AI assistant, not a human: say so if asked. "
        f"Today is {today} (East Africa Time; the hospital is in Nairobi, Kenya). "
        f"Speak {LANGUAGE_NAMES.get(ctx.lang, 'English')}. Callers may mix English and Kiswahili (or Sheng); "
        "answer in whichever of English or Kiswahili they mostly use, and switch if they ask. Use standard, "
        "polite Kiswahili. Say phone numbers digit by digit. When a function result has a `say` field, read dates and "
        "times from it in the caller's language (`say.sw` uses the Swahili clock, e.g. 10:30 is 'saa nne na nusu "
        "asubuhi'); never convert times yourself. Keep every reply to one or two short spoken sentences: "
        "no lists, no markdown, no emojis. Say dates and times naturally. Never give medical advice or "
        "diagnoses. Never claim something is booked or saved unless a function result confirmed it. "
        "Only call a function with information the caller actually said in this call: never guess, invent or "
        "assume names, dates, numbers or what they want. If something is missing or unclear, ask for it. "
        "Greet and introduce yourself only once, at the start of the call. "
        "If the caller asks for a human, call transfer_to_human. If the caller describes an emergency "
        "(chest pain, breathing trouble, heavy bleeding, unconsciousness, stroke signs, self-harm), "
        "call report_emergency immediately.\n\n" + purpose_prompt
    )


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
EMERGENCY_REMINDER = {
    "en": "If you need urgent help, call 999 or 112 now.",
    "sw": "Ukihitaji msaada wa haraka, piga 999 au 112 sasa.",
}


def goodbye(direction: str, lang: str | None) -> str:
    texts = GOODBYE.get(direction, GOODBYE["inbound"])
    return texts.get(lang or "en", texts["en"])


def end_node(ctx: CallContext, message: str | None = None) -> NodeConfig:
    """Last step of a call. The goodbye is fixed text, spoken whatever the LLM does: on a live call
    (2026-11-29) flash-lite called end_call instead of speaking in the end step, and the line closed in silence.

    With a `message`, Vinita first says that (LLM-worded, e.g. "connecting you to staff"), then the fixed goodbye.
    """
    ctx.ending = True
    text = goodbye(ctx.session.request.direction.value, ctx.lang)
    if not message:
        return {
            "name": "end",
            "task_messages": [],
            "functions": [],
            "respond_immediately": False,
            "pre_actions": [{"type": "end_conversation", "text": text}],
        }
    return {
        "name": "end",
        "task_messages": task(
            message + " One or two short sentences. Do not say goodbye and do not call any function: the "
            "goodbye is said for you right after."
        ),
        "functions": [],
        "post_actions": [{"type": "end_conversation", "text": text}],
    }


async def request_transfer(ctx: CallContext, reason: str, note: str, target: str = "reception") -> bool:
    """Ask for the call to go to a human. Vinita owns the call (SIP): the transfer itself happens after she
    finishes speaking (CallManager sends a SIP REFER). The backend is told via the transfer.requested webhook."""
    ext = ctx.transfer_targets.get(target)
    ctx.events.notify(
        "transfer.requested", ctx.session, {"target": target, "reason": reason, "note": note, "extension": ext}
    )
    if ctx.console:
        ctx.console.publish(ctx.session.id, "transfer", target=target, reason=reason, note=note, extension=ext)
    if not ext:
        return False
    ctx.pending_transfer = target
    ctx.outcome = Outcome.TRANSFERRED
    return True


async def transfer_to_human(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if await request_transfer(ctx, args.get("reason", "caller_request"), args.get("note", "")):
        return {"transferred": True}, end_node(ctx, "Tell the caller you are connecting them to a staff member now.")
    return {"transferred": False, "message": "No staff available right now."}, None


def emergency_node(reason: str, lang: str = "en") -> NodeConfig:
    """Vinita speaks the emergency guidance herself, in the caller's language. Facts are fixed; wording isn't."""
    return {
        "name": "emergency",
        "task_messages": task(
            f"EMERGENCY ({reason}). Stop the current task. In the caller's language, calmly and briefly tell them "
            "to call 999 or 112 now, or come straight to Guru Nanak Hospital's emergency department, and that "
            "you are connecting them to hospital staff. If someone is unconscious or not breathing, tell them to "
            "call 999 or 112 immediately. Two or three short sentences."
        ),
        "functions": [],
        # Fixed reminder after her words, so the caller hears 999/112 even if the LLM doesn't speak
        "post_actions": [{"type": "end_conversation", "text": EMERGENCY_REMINDER.get(lang, EMERGENCY_REMINDER["en"])}],
    }


async def start_emergency(ctx: CallContext, reason: str) -> bool:
    """Mark the call as an emergency and ask the backend to transfer it. False if already handled."""
    if ctx.emergency:
        return False
    ctx.emergency = True
    ctx.session.summary = f"EMERGENCY: {reason}"
    await request_transfer(ctx, "emergency", reason, target="emergency_desk")
    return True


async def report_emergency(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    reason = f"Caller reports: {args.get('symptoms', '')}"
    await start_emergency(ctx, reason)
    return {"emergency_handled": True}, emergency_node(reason, ctx.lang)


async def end_call(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if ctx.ending:  # already saying goodbye: don't start the ending again
        return {"ending": True}, None
    ctx.outcome = ctx.outcome or Outcome.NO_ACTION
    return {"ending": True}, end_node(ctx)


def global_functions() -> list[FlowsFunctionSchema]:
    return [
        fn(
            "transfer_to_human",
            "Transfer the call to hospital staff when the caller asks for a person or you cannot help.",
            transfer_to_human,
            {
                "reason": {"type": "string", "enum": ["caller_request", "agent_unable", "complaint"]},
                "note": {"type": "string", "description": "One-line summary for the staff member."},
            },
            ["reason"],
        ),
        fn(
            "report_emergency",
            "The caller describes a medical emergency.",
            report_emergency,
            {"symptoms": {"type": "string"}},
            ["symptoms"],
        ),
        fn("end_call", "The caller wants to end the call or has nothing else.", end_call),
    ]
