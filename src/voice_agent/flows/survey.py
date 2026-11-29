"""Post-visit satisfaction survey (outbound). Script: docs/call-flows.md#survey-flow-outbound."""

from loguru import logger
from pipecat.flows import FlowArgs, FlowManager, NodeConfig

from voice_agent.backend.client import BackendError, FeedbackUnsupported
from voice_agent.backend.models import Appointment, FeedbackIn
from voice_agent.flows.common import ctx_of, end_node, fn, needs_caller_answer, role_message, task
from voice_agent.flows.context import CallContext, SurveyAnswers
from voice_agent.flows.timefmt import spoken
from voice_agent.sessions.models import Outcome

RATING = {"type": "integer", "minimum": 1, "maximum": 5}
NULLABLE_RATING = {"type": ["integer", "null"], "minimum": 1, "maximum": 5}


def escalations(a: SurveyAnswers) -> list[dict]:
    """Which escalation.raised events a finished survey triggers (see docs/webhooks.md)."""
    out = []
    if a.health_concern:
        out.append({"type": "health_concern", "severity": "high"})
    if a.overall_rating is not None and a.overall_rating <= 2:
        out.append({"type": "low_rating", "severity": "high" if a.overall_rating == 1 else "medium"})
    if a.is_complaint:
        out.append({"type": "complaint", "severity": "medium"})
    return out


SURVEY_PROMPT = (
    "Purpose: a short satisfaction survey (under 3 minutes) about the patient's recent visit. "
    'Ratings are 1 (very bad) to 5 (excellent). Map spoken answers to numbers ("excellent"/"bora sana" = 5, '
    '"very good"/"nzuri sana" = 4 or 5, "okay"/"sawa"/"poa" = 3, "bad"/"mbaya" = 2, '
    '"very bad"/"mbaya sana" = 1). If unsure, repeat the number back. Be warm and never argue with feedback.'
)


def create_survey_flow(ctx: CallContext, appointment: Appointment) -> NodeConfig:
    """First confirm who answered. Visit details are personal data (Kenya DPA 2019), so the name of the
    doctor, the visit and the full name are only mentioned to the patient (live test 2026-11-29)."""
    s = ctx.session.request.context
    full = s.get("patient_name") or appointment.patient_name or ""
    first = full.split()[0] if full.split() else ""
    ctx.survey_visit = {
        "doctor": s.get("doctor_name") or appointment.doctor_label,
        "visit": spoken(appointment.start_at)[ctx.lang].rsplit(",", 1)[0],  # date only, in the call language
    }
    who = f"whether they are speaking with {first}" if first else "to speak with the patient"
    return {
        "name": "identify",
        "role_message": role_message(ctx, SURVEY_PROMPT),
        "task_messages": task(
            f"Greet them. Say you are {ctx.agent_name}, Guru Nanak Hospital's automated assistant, that the call "
            f"may be recorded for quality, and ask {who}. Do not mention the doctor, the visit, the patient's "
            "full name or anything about their health until the patient has confirmed it is them."
        ),
        "functions": [
            fn(
                "identity_answer",
                "Who answered the phone.",
                _identity,
                {
                    "is_patient": {"type": "boolean", "description": "The person confirmed they are the patient."},
                    "wrong_number": {
                        "type": "boolean",
                        "description": "They say nobody by that name uses this number.",
                    },
                },
                ["is_patient"],
            )
        ],
    }


@needs_caller_answer
async def _identity(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if args.get("is_patient"):
        return {"ok": True}, _consent_node(ctx)
    ctx.outcome = Outcome.NO_ACTION
    if args.get("wrong_number"):
        ctx.events.notify(
            "escalation.raised",
            ctx.session,
            {
                "type": "wrong_number",
                "severity": "low",
                "appointment_id": ctx.session.request.appointment_id,
                "note": "The person who answered says the patient does not use this number.",
            },
        )
        return {"ok": True}, end_node("Apologise for the wrong number, thank them, and say goodbye.")
    return {"ok": True}, end_node(
        "Thank them and say the hospital will try the patient another time. Do not say why you called or "
        "share any details. Say goodbye."
    )


def _consent_node(ctx: CallContext) -> NodeConfig:
    v = ctx.survey_visit or {}
    return {
        "name": "consent",
        "task_messages": task(
            f"Thank them. Say you are calling about their visit to {v.get('doctor')} on {v.get('visit')}, and "
            "ask if they have two minutes for a few quick questions."
        ),
        "functions": [
            fn(
                "consent_answer",
                "Record whether the patient agrees to the survey now.",
                _consent,
                {
                    "agree": {"type": "boolean"},
                    "call_later": {"type": "boolean", "description": "Patient asks to be called at another time."},
                    "preferred_time": {"type": "string"},
                },
                ["agree"],
            )
        ],
    }


@needs_caller_answer
async def _consent(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    if args.get("agree"):
        return {"ok": True}, _overall_node()
    if args.get("call_later"):
        ctx.events.notify(
            "escalation.raised",
            ctx.session,
            {
                "type": "callback_requested",
                "severity": "low",
                "appointment_id": ctx.session.request.appointment_id,
                "note": f"Call back: {args.get('preferred_time') or 'later'}",
            },
        )
        ctx.outcome = Outcome.NO_ACTION
        return {"ok": True}, end_node("Say you will call back then, thank them, and say goodbye.")
    ctx.outcome = Outcome.DECLINED
    return {"ok": True}, end_node("Say no problem, thank them, wish them good health, and say goodbye.")


def _overall_node() -> NodeConfig:
    return {
        "name": "overall",
        "task_messages": task("Ask: on a scale of 1 to 5, how would they rate their overall experience?"),
        "functions": [
            fn("record_overall_rating", "Overall experience rating.", _overall, {"rating": RATING}, ["rating"])
        ],
    }


@needs_caller_answer
async def _overall(args: FlowArgs, fm: FlowManager):
    ctx_of(fm).survey.overall_rating = int(args["rating"])
    return {"ok": True}, {
        "name": "details",
        "task_messages": task(
            "Thank them briefly, then ask one at a time, 1 to 5: the doctor, the waiting time, and the "
            "cleanliness of the hospital. They may skip any. Call the function once you have all three."
        ),
        "functions": [
            fn(
                "record_detail_ratings",
                "Ratings for doctor, waiting time, cleanliness (null if skipped).",
                _details,
                {
                    "doctor_rating": NULLABLE_RATING,
                    "wait_time_rating": NULLABLE_RATING,
                    "cleanliness_rating": NULLABLE_RATING,
                },
                ["doctor_rating", "wait_time_rating", "cleanliness_rating"],
            )
        ],
    }


@needs_caller_answer
async def _details(args: FlowArgs, fm: FlowManager):
    sv = ctx_of(fm).survey
    sv.doctor_rating = args.get("doctor_rating")
    sv.wait_time_rating = args.get("wait_time_rating")
    sv.cleanliness_rating = args.get("cleanliness_rating")
    return {"ok": True}, {
        "name": "comment",
        "task_messages": task("Ask if there is anything the hospital could do better. Listen fully."),
        "functions": [
            fn(
                "record_comment",
                "The patient's open feedback.",
                _comment,
                {
                    "comment": {"type": ["string", "null"], "description": "Their words, lightly cleaned up."},
                    "is_complaint": {"type": "boolean", "description": "Contains a specific complaint."},
                },
                ["comment", "is_complaint"],
            )
        ],
    }


@needs_caller_answer
async def _comment(args: FlowArgs, fm: FlowManager):
    sv = ctx_of(fm).survey
    sv.comment, sv.is_complaint = args.get("comment"), bool(args.get("is_complaint"))
    return {"ok": True}, {
        "name": "health",
        "task_messages": task("Ask how they are feeling now: better, the same, or worse since the visit?"),
        "functions": [
            fn(
                "record_health",
                "Whether the patient feels better since the visit.",
                _health,
                {"feeling_better": {"type": "boolean"}},
                ["feeling_better"],
            )
        ],
    }


@needs_caller_answer
async def _health(args: FlowArgs, fm: FlowManager):
    ctx = ctx_of(fm)
    ctx.survey.health_concern = not args.get("feeling_better", True)
    saved = await save_survey(ctx)
    if not saved:
        ctx.outcome = Outcome.FAILED
        return {"saved": False}, end_node("Apologise that you could not save their answers, thank them, say goodbye.")
    ctx.outcome = Outcome.COMPLETED
    if ctx.survey.health_concern:
        return {"saved": True}, end_node(
            "Say you are sorry they are not feeling better, that a member of the hospital team will call "
            "them back, and that if it gets worse they should come to the hospital or call 999 or 112. Say goodbye."
        )
    return {"saved": True}, end_node("Thank them for the feedback, wish them good health, say goodbye.")


async def save_survey(ctx: CallContext) -> bool:
    sv, appt_id = ctx.survey, ctx.session.request.appointment_id
    assert appt_id
    answers = FeedbackIn(
        overall_rating=sv.overall_rating or 3,
        doctor_rating=sv.doctor_rating,
        wait_time_rating=sv.wait_time_rating,
        cleanliness_rating=sv.cleanliness_rating,
        comment=sv.comment,
        health_concern=sv.health_concern,
        call_id=ctx.session.id,
        language=ctx.lang,
    )
    # Always kept on the session: they go to the backend in the session.ended webhook ("survey"),
    # which is how they reach the backend while it has no feedback endpoint.
    ctx.session.survey = answers.model_dump(mode="json")
    feedback_id = None
    try:
        feedback_id = (await ctx.backend.submit_feedback(appt_id, answers)).id
    except FeedbackUnsupported:
        logger.info(f"{ctx.session.id}: backend has no feedback endpoint yet; answers sent with session.ended")
    except BackendError as exc:
        logger.error(f"{ctx.session.id}: feedback save failed: {exc}")
        return False
    ctx.session.feedback_id = feedback_id
    for esc in escalations(sv):
        ctx.events.notify(
            "escalation.raised",
            ctx.session,
            {
                **esc,
                "appointment_id": appt_id,
                "feedback_id": feedback_id,
                "note": f"Rated {sv.overall_rating}/5. {sv.comment or ''}".strip(),
            },
        )
    return True
