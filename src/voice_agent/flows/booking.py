"""Booking / reschedule / cancel against the real HMS API. Script: docs/call-flows.md#booking-flow-inbound.

Backend rules that shape this flow (backend/docs/appointments.md):
- no slot holds: the booking itself locks the slot; 409 means it was just taken, so offer others
- bookings start `pending` (approval) or `pending_payment` (fees) or `approved`: say what is true
- "any doctor" = book by department; the backend assigns the least busy practitioner
- cancelling needs a reason
"""

import re
from datetime import date, datetime, timedelta

from pipecat.flows import FlowArgs, FlowManager, NodeConfig

from voice_agent.backend.client import BackendError, SlotUnavailable, nairobi_today
from voice_agent.backend.models import Appointment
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
    phone = ctx.session.request.patient_phone
    ctx.candidates = await ctx.backend.find_patients_by_phone(phone) if phone else []
    if ctx.session.patient_id:
        ctx.candidates = [p for p in ctx.candidates if p.id == ctx.session.patient_id] or ctx.candidates
    greeting = (
        f"Greet the caller: say you are {ctx.agent_name}, Guru Nanak Hospital's automated assistant, and that "
        "the call may be recorded for quality. "
    )
    node: NodeConfig = _verify_node(greeting) if ctx.candidates else _register_node(greeting)
    node["role_message"] = role_message(ctx, BOOKING_PROMPT)
    return node


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def say_reference(reference: str | None) -> str | None:
    """'APT-7K3QX9' -> 'A P T, 7 K 3 Q X 9' so TTS reads it character by character."""
    if not reference:
        return None
    head, _, tail = reference.partition("-")
    return f"{' '.join(head)}, {' '.join(tail)}" if tail else " ".join(reference)


def _status_guidance(appt: Appointment) -> str:
    if appt.status == "pending_payment":
        fee = f"{appt.fee_currency} {appt.fee_amount:,.0f}"
        return (
            f"The slot is reserved but not yet paid: tell them they will get an M-Pesa prompt on their phone to pay "
            f"{fee}, and the booking is secured once paid."
        )
    if appt.status == "pending":
        return (
            "Tell them their appointment request has been received and the hospital will confirm it. "
            "Do not say it is confirmed."
        )
    return "Tell them the appointment is confirmed, and to arrive 15 minutes early."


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
                "Check the patient's date of birth (and name).",
                _verify,
                {"date_of_birth": {"type": "string", "description": "YYYY-MM-DD"}, "name": {"type": "string"}},
                ["date_of_birth"],
            )
        ],
    }


@needs_caller_answer
async def _verify(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    dob = _date(args.get("date_of_birth"))
    if dob is None:
        return {"verified": False, "message": "Could not understand the date; ask again."}, None
    said = (args.get("name") or "").lower().split()

    def matches(p) -> bool:
        names = f"{p.first_name} {p.last_name} {p.full_name}".lower()
        name_ok = not said or said[0] in names
        if p.date_of_birth is None:  # provisional records may have no DOB: the name must match then
            return bool(said) and said[0] in names
        return p.date_of_birth == dob and name_ok

    found = [p for p in ctx.candidates if matches(p)]
    if len(found) == 1:
        ctx.patient = found[0]
        ctx.session.patient_id = ctx.patient.id
        return {"verified": True, "patient_first_name": ctx.patient.first_name}, _intent_node()
    ctx.verify_attempts += 1
    if ctx.verify_attempts >= 2:
        await request_transfer(ctx, "agent_unable", "Identity could not be verified.")
        return {"verified": False}, end_node(
            ctx, "Say you could not confirm the details and that a member of the reception team can help them."
        )
    return {"verified": False, "message": "Details do not match. Ask once more politely."}, None


def _register_node(prefix: str = "") -> NodeConfig:
    return {
        "name": "register",
        "task_messages": task(
            prefix + "This number is not registered, so register the patient. Ask for one thing at a time and "
            "wait for each answer: first their first name, then their last name, then their date of birth. "
            "Names are easy to mishear on the phone: if what you heard does not sound like a person's name (a "
            "sentence, an ordinary word, or something odd), say you didn't catch it and ask them to say it again "
            "or spell it; never register a name you are unsure of. Before registering, read back the full name, "
            "spelling it letter by letter, and the date of birth, and ask if that is correct. Only call "
            "register_patient after the caller has said yes; if they correct something, read it back again."
        ),
        "functions": [
            fn(
                "register_patient",
                "Register a new patient (both names are required by the hospital).",
                _register,
                {
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "date_of_birth": {"type": "string", "description": "YYYY-MM-DD"},
                    "caller_confirmed": {
                        "type": "boolean",
                        "description": "true only if you read back the spelled name and date of birth and the "
                        "caller said they are correct",
                    },
                },
                ["first_name", "last_name", "date_of_birth", "caller_confirmed"],
            )
        ],
    }


@needs_caller_answer
async def _register(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    first, last = (args.get("first_name") or "").strip(), (args.get("last_name") or "").strip()
    if not first or not last:
        return {"registered": False, "message": "Ask for both the first name and the last name."}, None
    if args.get("caller_confirmed") is not True:
        return {
            "registered": False,
            "message": "Not registered yet. Read back the full name, spelled letter by letter, and the date of "
            "birth, and ask the caller to confirm before registering.",
        }, None
    dob = _date(args.get("date_of_birth"))
    if dob is None:
        return {"registered": False, "message": "Could not understand the date; ask again."}, None
    if not ctx.session.request.patient_phone:
        return {"registered": False, "message": "Ask for their mobile number first."}, None
    try:
        ctx.patient = await ctx.backend.register_patient(
            first_name=first, last_name=last, phone=ctx.session.request.patient_phone, date_of_birth=dob
        )
    except BackendError as exc:
        return {"registered": False, "message": exc.message, "errors": exc.errors}, None
    ctx.session.patient_id = ctx.patient.id
    return {"registered": True, "patient_first_name": ctx.patient.first_name}, _intent_node()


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


def _appointment_view(a: Appointment) -> dict:
    return {
        "appointment_id": a.id,
        "reference": a.reference,
        "with": a.doctor_label,
        "status": a.status_label or a.status,
        "start_at": a.start_at.isoformat(),
        "say": spoken(a.start_at),
    }


@needs_caller_answer
async def _intent(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    intent = args.get("intent")
    if intent not in ("book", "reschedule", "cancel"):
        return {"error": "Ask the caller whether they want to book, reschedule or cancel."}, None
    ctx.intent = intent
    if intent == "book":
        return {"ok": True}, _doctor_node()
    assert ctx.patient
    ctx.upcoming = await ctx.backend.upcoming_appointments(ctx.patient.id)
    if not ctx.upcoming:
        return {"upcoming": []}, _anything_else_node("Tell them they have no upcoming appointments.")
    return {"upcoming": [_appointment_view(a) for a in ctx.upcoming]}, {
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
    ctx.selected = next((a for a in ctx.upcoming if a.id == args.get("appointment_id")), None)
    if ctx.selected is None:
        return {"error": "Use an appointment_id from the list you read out."}, None
    if ctx.intent == "reschedule":  # same doctor (or department) as before
        ctx.department = ctx.selected.department
        if ctx.selected.practitioner_id:
            doctors = await ctx.backend.list_practitioners()
            ctx.doctor = next((d for d in doctors if d.id == ctx.selected.practitioner_id), None)
        return {"ok": True}, _slots_node()
    return {"ok": True}, {
        "name": "confirm_cancel",
        "task_messages": task(
            "Read back the appointment, ask why they want to cancel, and ask them to confirm the cancellation."
        ),
        "functions": [
            fn(
                "cancel_appointment",
                "Cancel after the caller explicitly confirmed. The hospital requires a reason.",
                _cancel,
                {"confirmed": {"type": "boolean"}, "reason": {"type": "string", "description": "the caller's words"}},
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
    reason = (args.get("reason") or "").strip() or "Cancelled by the patient over the phone."
    try:
        await ctx.backend.cancel_appointment(ctx.selected.id, reason=f"{reason} (via {ctx.agent_name}, phone)")
    except BackendError as exc:  # e.g. inside the online-cancel cutoff
        return {"cancelled": False, "message": exc.message}, _anything_else_node(
            "Explain that it could not be cancelled and that reception can help."
        )
    ctx.session.appointment_ids.append(ctx.selected.id)
    ctx.outcome = Outcome.COMPLETED
    ctx.session.summary = f"cancelled {ctx.selected.reference or ctx.selected.id}"
    return {"cancelled": True, "reference": ctx.selected.reference}, _anything_else_node(
        "Confirm the appointment is cancelled."
    )


# --- doctor & slots ------------------------------------------------------
def _doctor_node() -> NodeConfig:
    return {
        "name": "doctor",
        "task_messages": task(
            "Ask which doctor or which clinic they need (or whether any available doctor is fine), and briefly "
            "what the visit is for. Use find_doctors to look up doctors and clinics."
        ),
        "functions": [
            fn(
                "find_doctors",
                "Search the hospital's doctors and clinics by name, specialty or clinic (e.g. 'dental', 'children').",
                _find_doctors,
                {"query": {"type": "string"}},
                ["query"],
            ),
            fn(
                "select_doctor",
                "The specific doctor the caller chose, from find_doctors results.",
                _select_doctor,
                {"doctor_id": {"type": "string"}, "visit_reason": {"type": "string"}},
                ["doctor_id"],
            ),
            fn(
                "select_clinic",
                "Any available doctor in this clinic (department), from find_doctors results.",
                _select_clinic,
                {
                    "department": {"type": "string", "description": "department slug"},
                    "visit_reason": {"type": "string"},
                },
                ["department"],
            ),
        ],
    }


def _matches(query: str, *fields: str | None) -> bool:
    words = [w for w in re.split(r"\W+", query.lower()) if len(w) > 2 and w not in {"doctor", "dr", "the", "any"}]
    hay = " ".join(f or "" for f in fields).lower()
    return not words or any(w in hay for w in words)


async def _find_doctors(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    query = args.get("query") or ""
    doctors = await ctx.backend.list_practitioners()
    departments = await ctx.backend.list_departments()
    found_d = [d for d in doctors if _matches(query, d.name, d.specialty, d.department and d.department.name)]
    found_c = [c for c in departments if _matches(query, c.name, c.slug)]
    return {
        "doctors": [
            {"doctor_id": d.id, "name": d.name, "specialty": d.specialty, "clinic": d.department and d.department.name}
            for d in (found_d or doctors)[:8]
        ],
        "clinics": [{"department": c.slug, "name": c.name} for c in (found_c or departments)],
    }, None


async def _select_doctor(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    ctx.doctor = next((d for d in await ctx.backend.list_practitioners() if d.id == args.get("doctor_id")), None)
    if ctx.doctor is None:
        return {"ok": False, "message": "Unknown doctor_id; call find_doctors first."}, None
    ctx.department = ctx.doctor.department
    ctx.visit_reason = args.get("visit_reason") or ctx.visit_reason
    return {"ok": True, "doctor": ctx.doctor.name}, _slots_node()


async def _select_clinic(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    ctx.department = next((c for c in await ctx.backend.list_departments() if c.slug == args.get("department")), None)
    if ctx.department is None:
        return {"ok": False, "message": "Unknown department; call find_doctors first."}, None
    ctx.doctor = None
    ctx.visit_reason = args.get("visit_reason") or ctx.visit_reason
    return {"ok": True, "clinic": ctx.department.name}, _slots_node()


def _slots_node() -> NodeConfig:
    return {
        "name": "slots",
        "task_messages": task(
            "Ask which day and whether morning or afternoon suits them, then call find_slots. Offer the returned "
            "options naturally; when they pick one, call choose_slot."
        ),
        "functions": [
            fn(
                "find_slots",
                "Free times for the chosen doctor or clinic.",
                _find_slots,
                {
                    "preferred_date": {"type": "string", "description": "YYYY-MM-DD; earliest acceptable day"},
                    "part_of_day": {"type": "string", "enum": ["morning", "afternoon", "any"]},
                },
                ["preferred_date"],
            ),
            fn(
                "choose_slot",
                "The time the caller picked.",
                _choose_slot,
                {"start_at": {"type": "string", "description": "start_at exactly as returned by find_slots"}},
                ["start_at"],
            ),
        ],
    }


async def _find_slots(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if ctx.doctor is None and ctx.department is None:
        return {"slots": [], "message": "No doctor or clinic chosen yet."}, _doctor_node()
    start = max(_date(args.get("preferred_date")) or nairobi_today(), nairobi_today())
    try:
        slots = await ctx.backend.availability(
            practitioner_id=ctx.doctor.id if ctx.doctor else None,
            department=ctx.department.slug if ctx.department else None,
            date_from=start,
            date_to=start + timedelta(days=SEARCH_DAYS),
        )
    except BackendError as exc:
        return {"slots": [], "message": exc.message}, None
    part = args.get("part_of_day", "any")
    if part == "morning":
        slots = [s for s in slots if s.start_at.hour < 12]
    elif part == "afternoon":
        slots = [s for s in slots if s.start_at.hour >= 12]
    ctx.offered_slots = slots[:MAX_SLOTS_OFFERED]
    who = ctx.doctor.name if ctx.doctor else f"any doctor in {ctx.department.name}"
    return {
        "with": who,
        "slots": [{"start_at": s.start_at.isoformat(), "say": spoken(s.start_at)} for s in ctx.offered_slots],
        **({} if ctx.offered_slots else {"message": "No free times in that window; suggest another day."}),
    }, None


async def _choose_slot(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    try:
        start = datetime.fromisoformat(args.get("start_at") or "")
    except ValueError:
        return {"ok": False, "message": "Use a start_at value from find_slots."}, None
    if not any(s.start_at == start for s in ctx.offered_slots):
        return {"ok": False, "message": "That time was not offered; call find_slots and offer real times."}, None
    ctx.chosen_start = start
    who = ctx.doctor.name if ctx.doctor else f"any available doctor in {ctx.department.name}"
    action = "move the appointment to" if ctx.intent == "reschedule" else "book"
    return {"ok": True, "with": who, "start_at": start.isoformat(), "say": spoken(start)}, {
        "name": "confirm",
        "task_messages": task(
            f"Read back: patient name, {who}, day, date and time, and ask whether you should {action} it. It is "
            "not done until they say yes: never say it is booked, confirmed or done before that."
        ),
        "functions": [
            fn(
                "confirm_booking",
                "The caller's answer to the read-back.",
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
    assert ctx.chosen_start and ctx.patient
    note = f"Booked by {ctx.agent_name} (AI voice assistant) over the phone, call {ctx.session.id}."
    try:
        if ctx.intent == "reschedule" and ctx.selected:
            appt = await ctx.backend.reschedule_appointment(
                ctx.selected.id,
                start_at=ctx.chosen_start,
                practitioner_id=ctx.doctor.id if ctx.doctor else None,
                reason=f"Rescheduled by the patient by phone (via {ctx.agent_name}).",
            )
        else:
            appt = await ctx.backend.book_appointment(
                patient_id=ctx.patient.id,
                start_at=ctx.chosen_start,
                practitioner_id=ctx.doctor.id if ctx.doctor else None,
                department=ctx.department.slug if ctx.department else None,
                reason=ctx.visit_reason,
                staff_notes=note,
            )
    except SlotUnavailable as exc:
        return {"booked": False, "message": f"{exc.message} Offer other times."}, _slots_node()
    except BackendError as exc:
        return {"booked": False, "message": exc.message}, _anything_else_node(
            "Explain the problem briefly and that reception can help."
        )
    ctx.session.appointment_ids.append(appt.id)
    ctx.outcome = Outcome.COMPLETED
    ctx.session.summary = f"{ctx.intent or 'book'}: {appt.reference} {appt.doctor_label} {appt.start_at.isoformat()}"
    return {
        "done": True,
        "status": appt.status,
        "reference": appt.reference,
        "say_reference": say_reference(appt.reference),
        "with": appt.doctor_label,
        "start_at": appt.start_at.isoformat(),
        "say": spoken(appt.start_at),
    }, _after_booking_node(
        ctx, f"{_status_guidance(appt)} Give them the booking reference, reading say_reference slowly."
    )


# --- email confirmation ---------------------------------------------------
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _after_booking_node(ctx: CallContext, prefix: str) -> NodeConfig:
    """The confirmation also goes by email: to the address on file, or one the caller spells now (optional)."""
    if not ctx.email_enabled:
        return _anything_else_node(prefix)
    if ctx.patient and ctx.patient.email:
        return _anything_else_node(prefix + " Say the confirmation will also be emailed to the address on their file.")
    return {
        "name": "email_offer",
        "task_messages": task(
            prefix + " Then ask if they would like the confirmation by email as well. If yes, ask them to spell "
            "their email address slowly, then read it back letter by letter (say 'at' for @ and 'dot' for .) and "
            "ask if it is correct. Only record it after they say it is correct. It is fine to say no."
        ),
        "functions": [
            fn(
                "email_answer",
                "Whether the caller wants the confirmation by email, and the address they confirmed.",
                _email_answer,
                {
                    "wants_email": {"type": "boolean"},
                    "email": {"type": "string", "description": "The address exactly as spelled and confirmed."},
                    "caller_confirmed": {
                        "type": "boolean",
                        "description": "true only if you read the address back and the caller said it is correct",
                    },
                },
                ["wants_email"],
            )
        ],
    }


@needs_caller_answer
async def _email_answer(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if not args.get("wants_email"):
        return {"ok": True}, _anything_else_node("Say no problem.")
    email = (args.get("email") or "").strip().lower().replace(" ", "")
    if not _EMAIL.match(email):
        return {"ok": False, "message": "That is not a full email address. Ask them to spell it again."}, None
    if args.get("caller_confirmed") is not True:
        return {"ok": False, "message": "Read the address back letter by letter and ask if it is correct."}, None
    ctx.session.contact_email = email
    return {"ok": True, "email": email}, _anything_else_node("Say the confirmation will be emailed after the call.")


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
    return {"ok": True}, end_node(ctx)
