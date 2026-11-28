"""Drive flow handlers directly (no audio, no LLM) against the mock backend."""

from datetime import date, timedelta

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
    assert node["name"] == "intent" and ctx.patient.name == "Amina Wanjiku"
    _, node = await booking._intent({"intent": "book"}, fm)
    assert node["name"] == "doctor"
    result, _ = await booking._find_doctors({"query": "skin"}, fm)
    assert result["doctors"] == []  # no doctor named 'skin' → departments offered
    result, _ = await booking._find_doctors({"query": "Dermatology"}, fm)
    doctor_id = result["doctors"][0]["doctor_id"]
    _, node = await booking._select_doctor({"doctor_id": doctor_id, "visit_reason": "rash"}, fm)
    assert node["name"] == "slots"

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    result, _ = await booking._find_slots({"preferred_date": tomorrow, "part_of_day": "morning"}, fm)
    assert 1 <= len(result["slots"]) <= booking.MAX_SLOTS_OFFERED
    assert "saa" in result["slots"][0]["say"]["sw"]
    result, node = await booking._hold_slot({"start_at": result["slots"][0]["start_at"]}, fm)
    assert result["held"] and node["name"] == "confirm"
    result, node = await booking._confirm({"confirmed": True}, fm)
    assert result["booked"] and node["name"] == "anything_else"
    assert ctx.outcome is Outcome.COMPLETED
    booked = ctx.backend.appointments[ctx.session.appointment_ids[0]]
    assert booked.reason == "rash" and booked.source == "voice_agent"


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
    ctx = _ctx(patient_phone="+254722111222")
    fm = FakeFlowManager(ctx)
    node = await booking.create_booking_flow(ctx)
    assert node["name"] == "register"
    _, node = await booking._register({"name": "Kevin Mwangi", "date_of_birth": "2001-07-09"}, fm)
    assert node["name"] == "intent" and ctx.session.patient_id == ctx.patient.id


async def test_survey_low_rating_saves_and_escalates():
    events = RecordingEvents()
    ctx = _ctx("survey", events=events)
    fm = FakeFlowManager(ctx)
    appt = await ctx.backend.get_appointment(DEMO_SURVEY_APPOINTMENT_ID)
    assert survey.create_survey_flow(ctx, appt)["name"] == "consent"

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
    assert ctx.outcome is Outcome.DECLINED and node["post_actions"] == [{"type": "end_conversation"}]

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
    assert ctx.emergency and node["post_actions"] == [{"type": "end_conversation"}]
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
    ):
        result, node = await handler(args, fm)
        assert node is None and "has not answered" in result["error"]
    ctx.caller_turns += 1  # the caller replied
    result, node = await booking._anything_else({"yes": False}, fm)
    assert node["name"] == "end"


async def test_choose_intent_without_an_intent_asks_instead_of_crashing():
    result, node = await booking._intent({}, FakeFlowManager(_ctx()))
    assert node is None and "book, reschedule or cancel" in result["error"]
