"""Drive flow handlers directly (no audio, no LLM) against the mock backend."""

from datetime import date, timedelta

from voice_agent.backend.client import nairobi_today
from voice_agent.backend.mock import DEMO_SURVEY_APPOINTMENT_ID, MockBackend
from voice_agent.flows import booking, survey
from voice_agent.flows.common import report_emergency, transfer_to_human
from voice_agent.flows.context import CallContext, SurveyAnswers
from voice_agent.sessions.models import Outcome

from conftest import FakeFlowManager, RecordingEvents, make_session


def _ctx(purpose="booking", events=None, **kw):
    return CallContext(
        caller_turns=99,  # these tests drive handlers as if the caller answered each step
        session=make_session(purpose, **kw),
        backend=MockBackend(),
        events=events or RecordingEvents(),
    )


async def test_booking_happy_path_books_through_backend():
    ctx = _ctx()
    fm = FakeFlowManager(ctx)
    node = await booking.create_booking_flow(ctx)
    assert node["name"] == "verify" and "Guru Nanak" in node["role_message"]

    _, node = await booking._verify({"date_of_birth": "1985-04-12"}, fm)
    assert node["name"] == "intent" and ctx.patient.full_name == "Amina Wanjiku"
    _, node = await booking._intent({"intent": "book"}, fm)
    assert node["name"] == "doctor"
    result, _ = await booking._find_doctors({"query": "children"}, fm)
    assert {"department": "paediatrics", "name": "Paediatrics"} in result["clinics"]
    result, _ = await booking._find_doctors({"query": "dental"}, fm)
    assert result["doctors"][0]["name"] == "Dr. Harpreet Singh"
    _, node = await booking._select_clinic({"department": "general-opd", "visit_reason": "fever"}, fm)
    assert node["name"] == "slots" and ctx.doctor is None and ctx.department.slug == "general-opd"

    tomorrow = (nairobi_today() + timedelta(days=1)).isoformat()
    result, _ = await booking._find_slots({"preferred_date": tomorrow, "part_of_day": "morning"}, fm)
    assert 1 <= len(result["slots"]) <= booking.MAX_SLOTS_OFFERED and "General OPD" in result["with"]
    assert "saa" in result["slots"][0]["say"]["sw"]
    bad, node = await booking._choose_slot({"start_at": "2031-01-01T08:00:00+03:00"}, fm)
    assert bad["ok"] is False and node is None  # can't book a time that wasn't offered
    result, node = await booking._choose_slot({"start_at": result["slots"][0]["start_at"]}, fm)
    assert result["ok"] and node["name"] == "confirm"
    result, node = await booking._confirm({"confirmed": True}, fm)
    assert result["done"] and result["status"] == "pending" and result["reference"].startswith("APT-")
    assert result["say_reference"].startswith("A P T, ") and node["name"] == "anything_else"
    assert "will confirm" in node["task_messages"][0]["content"]  # pending: don't claim it's confirmed
    assert ctx.outcome is Outcome.COMPLETED
    booked = ctx.backend.appointments[ctx.session.appointment_ids[0]]
    assert booked.reason == "fever" and booked.status == "pending"


async def test_taken_slot_sends_vinita_back_to_offer_other_times():
    from voice_agent.backend import SlotUnavailable

    ctx = _ctx()
    fm = FakeFlowManager(ctx)
    await booking.create_booking_flow(ctx)
    await booking._verify({"date_of_birth": "1985-04-12"}, fm)
    await booking._intent({"intent": "book"}, fm)
    await booking._select_clinic({"department": "general-opd"}, fm)
    slots, _ = await booking._find_slots({"preferred_date": (nairobi_today() + timedelta(days=1)).isoformat()}, fm)
    await booking._choose_slot({"start_at": slots["slots"][0]["start_at"]}, fm)

    async def taken(**kw):
        raise SlotUnavailable(409, "This time slot is no longer available. Please choose another time.")

    ctx.backend.book_appointment = taken
    result, node = await booking._confirm({"confirmed": True}, fm)
    assert result["booked"] is False and node["name"] == "slots" and "Offer other times" in result["message"]


async def test_cancel_requires_and_sends_a_reason():
    ctx = _ctx()
    fm = FakeFlowManager(ctx)
    await booking.create_booking_flow(ctx)
    await booking._verify({"date_of_birth": "1985-04-12"}, fm)
    await booking._intent({"intent": "book"}, fm)
    await booking._select_clinic({"department": "general-opd"}, fm)
    slots, _ = await booking._find_slots({"preferred_date": (nairobi_today() + timedelta(days=1)).isoformat()}, fm)
    await booking._choose_slot({"start_at": slots["slots"][0]["start_at"]}, fm)
    booked, _ = await booking._confirm({"confirmed": True}, fm)
    result, node = await booking._intent({"intent": "cancel"}, fm)
    assert result["upcoming"][0]["reference"] == booked["reference"] and node["name"] == "pick"
    await booking._pick({"appointment_id": result["upcoming"][0]["appointment_id"]}, fm)
    result, _ = await booking._cancel({"confirmed": True}, fm)  # caller gave no reason: a default is sent
    assert result["cancelled"] and ctx.backend.appointments[ctx.selected.id].status == "cancelled"


async def test_wrong_dob_twice_transfers_to_reception():
    events = RecordingEvents()
    ctx = _ctx(events=events)
    fm = FakeFlowManager(ctx)
    await booking.create_booking_flow(ctx)
    r, node = await booking._verify({"date_of_birth": "1990-01-01"}, fm)
    assert r["verified"] is False and node is None
    _, node = await booking._verify({"date_of_birth": "1990-01-01"}, fm)
    assert node["name"] == "end" and events.events() == ["transfer.requested"]
    assert ctx.patient is None


async def test_unknown_caller_is_registered():
    ctx = _ctx(patient_phone="+254799000111")  # not a known patient
    fm = FakeFlowManager(ctx)
    node = await booking.create_booking_flow(ctx)
    assert node["name"] == "register"
    r, node = await booking._register({"first_name": "Kevin", "date_of_birth": "2001-07-09"}, fm)
    assert r["registered"] is False and node is None  # the hospital needs both names
    details = {"first_name": "Kevin", "last_name": "Mwangi", "date_of_birth": "2001-07-09"}
    r, node = await booking._register(details, fm)
    assert r["registered"] is False and node is None and ctx.patient is None  # not read back and confirmed yet
    _, node = await booking._register({**details, "caller_confirmed": True}, fm)
    assert node["name"] == "intent" and ctx.session.patient_id == ctx.patient.id
    assert ctx.patient.registration_status == "provisional"


async def test_survey_low_rating_saves_and_escalates():
    events = RecordingEvents()
    ctx = _ctx("survey", events=events)
    fm = FakeFlowManager(ctx)
    appt = await ctx.backend.get_appointment(DEMO_SURVEY_APPOINTMENT_ID)
    first = survey.create_survey_flow(ctx, appt)
    assert first["name"] == "identify" and "Dr." not in first["task_messages"][0]["content"]  # no details yet
    _, node = await survey._identity({"is_patient": True}, fm)
    assert node["name"] == "consent" and appt.doctor_label in node["task_messages"][0]["content"]
    _, node = await survey._consent({"agree": True}, fm)
    _, node = await survey._overall({"rating": 1}, fm)
    _, node = await survey._details({"doctor_rating": 4, "wait_time_rating": 1, "cleanliness_rating": None}, fm)
    _, node = await survey._comment({"comment": "Waited three hours at billing", "is_complaint": True}, fm)
    result, node = await survey._health({"feeling_better": True}, fm)

    assert result["saved"] and node["name"] == "end" and ctx.outcome is Outcome.COMPLETED
    fb = ctx.backend.feedback[DEMO_SURVEY_APPOINTMENT_ID]
    assert (fb.overall_rating, fb.wait_time_rating, fb.cleanliness_rating) == (1, 1, None)
    types = [d["type"] for e, d in events.sent if e == "escalation.raised"]
    assert types == ["low_rating", "complaint"]


async def test_survey_declined_and_call_later():
    ctx = _ctx("survey")
    _, node = await survey._consent({"agree": False}, FakeFlowManager(ctx))
    assert ctx.outcome is Outcome.DECLINED
    assert node["post_actions"] == [
        {"type": "end_conversation", "text": "Thank you for your time. Goodbye from Guru Nanak Hospital."}
    ]

    events = RecordingEvents()
    ctx = _ctx("survey", events=events)
    await survey._consent({"agree": False, "call_later": True, "preferred_time": "evening"}, FakeFlowManager(ctx))
    assert ctx.outcome is Outcome.NO_ACTION
    assert events.sent[0][1]["type"] == "callback_requested"


def test_escalation_rules():
    assert survey.escalations(SurveyAnswers(overall_rating=5)) == []
    assert survey.escalations(SurveyAnswers(overall_rating=2))[0] == {"type": "low_rating", "severity": "medium"}
    assert survey.escalations(SurveyAnswers(overall_rating=4, health_concern=True))[0]["severity"] == "high"


async def test_transfer_handles_no_staff_available():
    ctx = _ctx()  # no transfer extensions configured
    result, node = await transfer_to_human({"reason": "caller_request"}, FakeFlowManager(ctx))
    assert result["transferred"] is False and node is None and ctx.outcome is None


async def test_emergency_requests_transfer_and_ends():
    events = RecordingEvents()
    ctx = _ctx(events=events, language="sw")
    _, node = await report_emergency({"symptoms": "chest pain"}, FakeFlowManager(ctx))
    assert events.sent[0][1]["reason"] == "emergency" and "999 or 112" in node["task_messages"][0]["content"]
    assert ctx.emergency and "999" in node["post_actions"][0]["text"]  # fixed reminder, even if the LLM is silent
    _, again = await report_emergency({"symptoms": "chest pain"}, FakeFlowManager(ctx))
    assert len(events.sent) == 1  # transfer requested only once
    assert ctx.pending_transfer is None  # no emergency extension configured: advice only


async def test_emergency_with_configured_desk_queues_transfer():
    ctx = _ctx()
    ctx.transfer_targets = {"emergency_desk": "2999", "reception": "2000"}
    await report_emergency({"symptoms": "not breathing"}, FakeFlowManager(ctx))
    assert ctx.pending_transfer == "emergency_desk" and ctx.outcome is Outcome.TRANSFERRED


async def test_agent_introduces_herself_as_vinita():
    ctx = _ctx()
    node = await booking.create_booking_flow(ctx)
    assert "You are Vinita" in node["role_message"]
    assert "you are Vinita" in node["task_messages"][0]["content"]

    sctx = _ctx("survey")
    appt = await sctx.backend.get_appointment(DEMO_SURVEY_APPOINTMENT_ID)
    assert "you are Vinita" in survey.create_survey_flow(sctx, appt)["task_messages"][0]["content"]


def test_prompt_is_localised_for_kenya():
    from voice_agent.flows.common import role_message

    prompt = role_message(_ctx(language="sw"), "")
    assert "Speak Kiswahili" in prompt and "East Africa Time" in prompt and "Nairobi, Kenya" in prompt
    assert "Hindi" not in prompt and "India" not in prompt


async def test_answer_functions_wait_for_the_caller():
    """Vinita must not answer her own question (live call: anything_else(no) + end_call before speaking)."""
    ctx = _ctx()
    ctx.caller_turns = ctx.node_entry_turns = 3  # step just began, caller hasn't spoken since
    fm = FakeFlowManager(ctx)
    for handler, args in (
        (booking._anything_else, {"yes": False}),
        (booking._intent, {"intent": "book"}),
        (survey._consent, {"agree": True}),
        (survey._identity, {"is_patient": True}),
    ):
        result, node = await handler(args, fm)
        assert node is None and "has not answered" in result["error"]
    ctx.caller_turns += 1  # the caller replied
    result, node = await booking._anything_else({"yes": False}, fm)
    assert node["name"] == "end"


async def test_choose_intent_without_an_intent_asks_instead_of_crashing():
    result, node = await booking._intent({}, FakeFlowManager(_ctx()))
    assert node is None and "book, reschedule or cancel" in result["error"]


async def test_survey_shares_nothing_with_someone_else_and_flags_wrong_numbers():
    events = RecordingEvents()
    ctx = _ctx("survey", events=events)
    appt = await ctx.backend.get_appointment(DEMO_SURVEY_APPOINTMENT_ID)
    survey.create_survey_flow(ctx, appt)
    _, node = await survey._identity({"is_patient": False}, FakeFlowManager(ctx))
    assert node["name"] == "end" and appt.doctor_label not in str(node) and events.events() == []
    _, node = await survey._identity({"is_patient": False, "wrong_number": True}, FakeFlowManager(ctx))
    assert node["name"] == "end" and events.sent[-1][1]["type"] == "wrong_number"
    assert ctx.outcome is Outcome.NO_ACTION


async def test_survey_completes_when_backend_has_no_feedback_endpoint():
    from voice_agent.backend import FeedbackUnsupported

    ctx = _ctx("survey")
    fm = FakeFlowManager(ctx)

    async def unsupported(*a, **k):
        raise FeedbackUnsupported(404, "Resource not found.")

    ctx.backend.submit_feedback = unsupported
    await survey._consent({"agree": True}, fm)
    await survey._overall({"rating": 5}, fm)
    await survey._details({"doctor_rating": 5, "wait_time_rating": 4, "cleanliness_rating": 5}, fm)
    await survey._comment({"comment": "Very kind nurses", "is_complaint": False}, fm)
    result, node = await survey._health({"feeling_better": True}, fm)
    assert result["saved"] and ctx.outcome is Outcome.COMPLETED and ctx.session.feedback_id is None
    assert ctx.session.survey["overall_rating"] == 5 and ctx.session.survey["comment"] == "Very kind nurses"


async def test_goodbye_is_fixed_text_so_the_call_never_ends_in_silence():
    """Live call 2026-11-29: the LLM called end_call instead of speaking, and the line closed silently."""
    from voice_agent.flows.common import end_call

    ctx = _ctx()
    fm = FakeFlowManager(ctx)
    _, node = await booking._anything_else({"yes": False}, fm)
    assert node["respond_immediately"] is False and node["functions"] == []
    assert node["pre_actions"] == [
        {"type": "end_conversation", "text": "Thank you for calling Guru Nanak Hospital. Goodbye."}
    ]
    assert await end_call({}, fm) == ({"ending": True}, None)  # already ending: no second goodbye step

    sw = _ctx(language="sw")
    _, node = await end_call({}, FakeFlowManager(sw))
    assert node["pre_actions"][0]["text"].startswith("Asante kwa kupiga simu")


async def test_booking_offers_email_when_none_on_file_and_needs_a_confirmed_address():
    ctx = _ctx(patient_phone="+254799000111")
    ctx.email_enabled = True
    ctx.patient = await ctx.backend.register_patient(
        first_name="Kevin", last_name="Mwangi", phone="+254799000111", date_of_birth=date(2001, 7, 9)
    )
    node = booking._after_booking_node(ctx, "Booked.")
    assert node["name"] == "email_offer"
    fm = FakeFlowManager(ctx)
    r, node = await booking._email_answer({"wants_email": True, "email": "kevin at mail"}, fm)
    assert node is None and "not a full email" in r["message"]
    r, node = await booking._email_answer({"wants_email": True, "email": "Kevin.M@example.com"}, fm)
    assert node is None and ctx.session.contact_email is None  # not read back yet
    _, node = await booking._email_answer(
        {"wants_email": True, "email": "Kevin.M@example.com", "caller_confirmed": True}, fm
    )
    assert node["name"] == "anything_else" and ctx.session.contact_email == "kevin.m@example.com"

    ctx.patient.email = "on.file@example.com"  # an address on the record: no need to ask
    assert booking._after_booking_node(ctx, "Booked.")["name"] == "anything_else"
    ctx.email_enabled = False
    assert booking._after_booking_node(ctx, "Booked.")["name"] == "anything_else"
