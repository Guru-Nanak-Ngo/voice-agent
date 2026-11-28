"""Inbound booking / reschedule / cancel. Script: docs/call-flows.md#booking-flow-inbound."""

from datetime import date, datetime, timedelta

from pipecat.flows import FlowArgs, FlowManager, NodeConfig

from voice_agent.backend.client import BackendError, SlotUnavailable
from voice_agent.flows.common import ctx_of, end_node, fn, needs_caller_answer, request_transfer, role_message, task
from voice_agent.flows.context import CallContext
from voice_agent.flows.timefmt import spoken
from voice_agent.sessions.models import Outcome

MAX_SLOTS_OFFERED = 3
SEARCH_DAYS = 7

BOOKING_PROMPT = (
    "Purpose: help the caller book, reschedule or cancel a hospital appointment. Confirm identity before "
    "discussing any appointment. Offer at most three time options at once. Before booking, cancelling or "
    "rescheduling, read the details back and get a clear yes."
)


async def create_booking_flow(ctx: CallContext) -> NodeConfig:
    """Pick the first node: verify a known caller, or register an unknown one."""
    ctx.candidates = await ctx.backend.find_patients_by_phone(ctx.session.request.patient_phone)
    if ctx.session.patient_id:
        ctx.candidates = [p for p in ctx.candidates if p.id == ctx.session.patient_id] or ctx.candidates
    greeting = (
        f"Greet the caller: say you are {ctx.agent_name}, Guru Nanak Hospital's automated assistant, and that "
        "the call may be recorded for quality. "
    )
    node: NodeConfig = _verify_node(greeting) if ctx.candidates else _register_node(greeting)
    node["role_message"] = role_message(ctx, BOOKING_PROMPT)
    return node


# --- identity ------------------------------------------------------------
def _verify_node(prefix: str = "") -> NodeConfig:
    return {
        "name": "verify",
        "task_messages": task(
            prefix + "To confirm identity, ask for the patient's date of birth (and full "
            "name if they are calling for a family member)."
        ),
        "functions": [
            fn(
                "verify_identity",
                "Check the patient's date of birth.",
                _verify,
                {"date_of_birth": {"type": "string", "description": "YYYY-MM-DD"}, "name": {"type": "string"}},
                ["date_of_birth"],
            )
        ],
    }


@needs_caller_answer
async def _verify(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    try:
        dob = date.fromisoformat(args["date_of_birth"])
    except ValueError:
        return {"verified": False, "message": "Could not understand the date; ask again."}, None
    name = (args.get("name") or "").lower()
    matches = [p for p in ctx.candidates if p.date_of_birth == dob and (not name or name.split()[0] in p.name.lower())]
    if len(matches) == 1:
        ctx.patient = matches[0]
        ctx.session.patient_id = ctx.patient.id
        return {"verified": True, "patient_first_name": ctx.patient.name.split()[0]}, _intent_node()
    ctx.verify_attempts += 1
    if ctx.verify_attempts >= 2:
        await request_transfer(ctx, "agent_unable", "Identity could not be verified.")
        return {"verified": False}, end_node(
            "Say you could not confirm the details and are connecting them to the reception desk."
        )
    return {"verified": False, "message": "Details do not match. Ask once more politely."}, None


def _register_node(prefix: str = "") -> NodeConfig:
    return {
        "name": "register",
        "task_messages": task(
            prefix + "This number is not registered. Ask for the patient's full name and "
            "date of birth to register them."
        ),
        "functions": [
            fn(
                "register_patient",
                "Register a new patient.",
                _register,
                {"name": {"type": "string"}, "date_of_birth": {"type": "string", "description": "YYYY-MM-DD"}},
                ["name", "date_of_birth"],
            )
        ],
    }


@needs_caller_answer
async def _register(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    try:
        dob = date.fromisoformat(args["date_of_birth"])
    except ValueError:
        return {"registered": False, "message": "Could not understand the date; ask again."}, None
    try:
        ctx.patient = await ctx.backend.register_patient(
            name=args["name"], phone=ctx.session.request.patient_phone, date_of_birth=dob, preferred_language=ctx.lang
        )
    except BackendError as exc:
        return {"registered": False, "message": exc.message, "errors": exc.errors}, None
    ctx.session.patient_id = ctx.patient.id
    return {"registered": True}, _intent_node()


# --- intent --------------------------------------------------------------
def _intent_node() -> NodeConfig:
    return {
        "name": "intent",
        "task_messages": task("Ask whether they want to book a new appointment, reschedule, or cancel one."),
        "functions": [
            fn(
                "choose_intent",
                "What the caller wants to do. Call it only after the caller has said it in this call; never guess.",
                _intent,
                {"intent": {"type": "string", "enum": ["book", "reschedule", "cancel"]}},
                ["intent"],
            )
        ],
    }


@needs_caller_answer
async def _intent(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    intent = args.get("intent")
    if intent not in ("book", "reschedule", "cancel"):
        return {"error": "Ask the caller whether they want to book, reschedule or cancel."}, None
    ctx.intent = intent
    if ctx.intent == "book":
        return {"ok": True}, _doctor_node()
    assert ctx.patient
    ctx.upcoming = await ctx.backend.list_upcoming_appointments(ctx.patient.id)
    if not ctx.upcoming:
        return {"upcoming": []}, _anything_else_node("Tell them they have no upcoming appointments.")
    listing = [
        {"appointment_id": a.id, "doctor": a.doctor.name, "start_at": a.start_at.isoformat(), "say": spoken(a.start_at)}
        for a in ctx.upcoming
    ]
    return {"upcoming": listing}, {
        "name": "pick",
        "task_messages": task("Read out their upcoming appointments briefly and ask which one they mean."),
        "functions": [
            fn(
                "pick_appointment",
                "The appointment the caller chose.",
                _pick,
                {"appointment_id": {"type": "string", "enum": [a.id for a in ctx.upcoming]}},
                ["appointment_id"],
            )
        ],
    }


@needs_caller_answer
async def _pick(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    ctx.selected = next(a for a in ctx.upcoming if a.id == args["appointment_id"])
    if ctx.intent == "reschedule":
        ctx.doctor = next(iter(await ctx.backend.find_doctors(search=ctx.selected.doctor.name)), None)
        return {"ok": True}, _slots_node()
    return {"ok": True}, {
        "name": "confirm_cancel",
        "task_messages": task("Read back the appointment and ask them to confirm the cancellation."),
        "functions": [
            fn(
                "cancel_appointment",
                "Cancel after explicit confirmation.",
                _cancel,
                {"confirmed": {"type": "boolean"}, "reason": {"type": "string"}},
                ["confirmed"],
            )
        ],
    }


@needs_caller_answer
async def _cancel(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if not args.get("confirmed"):
        return {"cancelled": False}, _anything_else_node("Say the appointment is unchanged.")
    assert ctx.selected
    await ctx.backend.cancel_appointment(ctx.selected.id, reason=args.get("reason"))
    ctx.session.appointment_ids.append(ctx.selected.id)
    ctx.outcome = Outcome.COMPLETED
    return {"cancelled": True}, _anything_else_node("Confirm the appointment is cancelled.")


# --- doctor & slots ------------------------------------------------------
def _doctor_node() -> NodeConfig:
    return {
        "name": "doctor",
        "task_messages": task(
            "Ask which doctor or which kind of doctor/department they need, and briefly what the visit is for."
        ),
        "functions": [
            fn(
                "find_doctors",
                "Search doctors by name or department (e.g. 'skin', 'Dermatology').",
                _find_doctors,
                {"query": {"type": "string"}},
                ["query"],
            ),
            fn(
                "select_doctor",
                "The doctor the caller chose from find_doctors results.",
                _select_doctor,
                {"doctor_id": {"type": "string"}, "visit_reason": {"type": "string"}},
                ["doctor_id"],
            ),
        ],
    }


async def _find_doctors(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    found = await ctx.backend.find_doctors(search=args["query"])
    if not found:
        depts = await ctx.backend.list_departments()
        return {"doctors": [], "departments": [d.name for d in depts]}, None
    return {"doctors": [{"doctor_id": d.id, "name": d.name, "department": d.department.name} for d in found]}, None


async def _select_doctor(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    ctx.doctor = next((d for d in await ctx.backend.find_doctors() if d.id == args["doctor_id"]), None)
    if ctx.doctor is None:
        return {"ok": False, "message": "Unknown doctor_id; call find_doctors first."}, None
    fm.state["visit_reason"] = args.get("visit_reason")
    return {"ok": True}, _slots_node()


def _slots_node() -> NodeConfig:
    return {
        "name": "slots",
        "task_messages": task(
            "Ask which day and whether morning or afternoon suits them, then call find_slots. "
            "Offer the returned options naturally; when they pick one call hold_slot."
        ),
        "functions": [
            fn(
                "find_slots",
                "Free slots for the chosen doctor.",
                _find_slots,
                {
                    "preferred_date": {"type": "string", "description": "YYYY-MM-DD; earliest acceptable day"},
                    "part_of_day": {"type": "string", "enum": ["morning", "afternoon", "any"]},
                },
                ["preferred_date"],
            ),
            fn(
                "hold_slot",
                "Reserve the slot the caller picked.",
                _hold_slot,
                {"start_at": {"type": "string", "description": "start_at exactly as returned by find_slots"}},
                ["start_at"],
            ),
        ],
    }


async def _find_slots(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if ctx.doctor is None:
        return {"slots": [], "message": "No doctor selected."}, _doctor_node()
    try:
        start = max(date.fromisoformat(args["preferred_date"]), date.today())
    except ValueError:
        start = date.today()
    slots = await ctx.backend.list_slots(ctx.doctor.id, from_date=start, to_date=start + timedelta(days=SEARCH_DAYS))
    part = args.get("part_of_day", "any")
    if part == "morning":
        slots = [s for s in slots if s.start_at.hour < 12]
    elif part == "afternoon":
        slots = [s for s in slots if s.start_at.hour >= 12]
    ctx.offered_slots = slots[:MAX_SLOTS_OFFERED]
    return {
        "doctor": ctx.doctor.name,
        "slots": [{"start_at": s.start_at.isoformat(), "say": spoken(s.start_at)} for s in ctx.offered_slots],
    }, None


async def _hold_slot(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    try:
        start = datetime.fromisoformat(args["start_at"])
    except ValueError:
        return {"held": False, "message": "Use a start_at value from find_slots."}, None
    assert ctx.doctor
    try:
        ctx.hold = await ctx.backend.create_hold(doctor_id=ctx.doctor.id, start_at=start)
    except SlotUnavailable:
        return {"held": False, "message": "That slot was just taken; call find_slots again."}, None
    ctx.hold_start = start
    return {"held": True, "doctor": ctx.doctor.name, "start_at": start.isoformat(), "say": spoken(start)}, {
        "name": "confirm",
        "task_messages": task("Read back: patient name, doctor, day, date and time. Ask them to confirm."),
        "functions": [
            fn(
                "confirm_booking",
                "Caller's answer to the read-back.",
                _confirm,
                {"confirmed": {"type": "boolean"}},
                ["confirmed"],
            )
        ],
    }


@needs_caller_answer
async def _confirm(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if not args.get("confirmed"):
        return {"booked": False}, _slots_node()
    assert ctx.hold and ctx.patient
    try:
        if ctx.intent == "reschedule" and ctx.selected:
            appt = await ctx.backend.reschedule_appointment(ctx.selected.id, hold_id=ctx.hold.id)
        else:
            appt = await ctx.backend.create_appointment(
                hold_id=ctx.hold.id,
                patient_id=ctx.patient.id,
                reason=fm.state.get("visit_reason"),
                call_id=ctx.session.id,
            )
    except SlotUnavailable:
        return {"booked": False, "message": "The hold expired; find slots again."}, _slots_node()
    ctx.session.appointment_ids.append(appt.id)
    ctx.outcome = Outcome.COMPLETED
    ctx.session.summary = f"{ctx.intent or 'book'}: {appt.doctor.name} at {appt.start_at.isoformat()}"
    return {
        "booked": True,
        "doctor": appt.doctor.name,
        "start_at": appt.start_at.isoformat(),
        "say": spoken(appt.start_at),
    }, _anything_else_node("Confirm the appointment is booked, and remind them to arrive 15 minutes early.")


def _anything_else_node(prefix: str) -> NodeConfig:
    return {
        "name": "anything_else",
        "task_messages": task(prefix + " Then ask if there is anything else you can help with."),
        "functions": [
            fn(
                "anything_else",
                "Whether the caller needs something else.",
                _anything_else,
                {"yes": {"type": "boolean"}},
                ["yes"],
            )
        ],
    }


@needs_caller_answer
async def _anything_else(args: FlowArgs, fm: FlowManager):
    if args.get("yes"):
        return {"ok": True}, _intent_node()
    ctx = ctx_of(fm)
    ctx.outcome = ctx.outcome or Outcome.NO_ACTION
    return {"ok": True}, end_node()
