"""Discharge follow-up wording: an email and a short SMS, in English or Kiswahili.

The doctor's instructions (follow_up, patient_advice, medications) are passed through exactly as signed:
nothing medical is generated or paraphrased here. The SMS leaves out medications and advice (phones are
often shared); the email carries the full instructions. Every message ends with the emergency numbers.
"""

from dataclasses import dataclass
from html import escape

from voice_agent.backend.client import NAIROBI
from voice_agent.flows.timefmt import english_datetime, swahili_datetime
from voice_agent.followups.models import FollowUpRequest
from voice_agent.sessions.models import Language


@dataclass(frozen=True)
class Composed:
    subject: str
    html: str
    sms: str


_TEXT = {
    Language.EN: {
        "subject": "After your visit to {hospital}",
        "greeting": "Hello {name},",
        "thanks": "Thank you for visiting {hospital}. We hope you are feeling better.",
        "seen": "You were seen in {where}.",
        "follow_up": "Your doctor's follow-up instructions",
        "advice": "Advice",
        "medications": "Your medicines",
        "medications_note": "Take your medicines as prescribed.",
        "next": "Your next appointment",
        "next_sms": "Next appointment: {when}",
        "worse": "If you feel worse, or are worried, come back to the hospital{call}.",
        "call": " or call us on {phone}",
        "emergency": "In an emergency call 999 or 112.",
        "signoff": "Get well soon,",
        "sms_hello": "Hi {name}, thank you for visiting {hospital}.",
        "sms_follow_up": "Follow-up: {text}",
        "sms_worse": "If you feel worse, come back{call}. Emergency: 999/112.",
        "sms_call": " or call {phone}",
    },
    Language.SW: {
        "subject": "Baada ya ziara yako {hospital}",
        "greeting": "Habari {name},",
        "thanks": "Asante kwa kutembelea {hospital}. Tunatumai unajisikia vizuri zaidi.",
        "seen": "Ulihudumiwa {where}.",
        "follow_up": "Maagizo ya daktari wako",
        "advice": "Ushauri",
        "medications": "Dawa zako",
        "medications_note": "Tumia dawa zako kama ulivyoelekezwa.",
        "next": "Miadi yako ijayo",
        "next_sms": "Miadi ijayo: {when}",
        "worse": "Ukijisikia vibaya zaidi au una wasiwasi, rudi hospitalini{call}.",
        "call": " au utupigie kwa {phone}",
        "emergency": "Kwa dharura piga 999 au 112.",
        "signoff": "Tunakutakia afya njema,",
        "sms_hello": "Habari {name}, asante kwa kutembelea {hospital}.",
        "sms_follow_up": "Maagizo ya daktari: {text}",
        "sms_worse": "Ukijisikia vibaya zaidi, rudi hospitalini{call}. Dharura: 999/112.",
        "sms_call": " au piga {phone}",
    },
}

SMS_MAX = 459  # three GSM segments; longer follow-up text is shortened (the email has it in full)


def _when(req: FollowUpRequest) -> str | None:
    appt = req.next_appointment
    if not appt:
        return None
    local = appt.start_at.astimezone(NAIROBI)
    when = swahili_datetime(local) if req.language is Language.SW else english_datetime(local)
    extras = ", ".join(p for p in (appt.with_, appt.reference) if p)
    return f"{when} ({extras})" if extras else when


def compose(req: FollowUpRequest, *, hospital: str, hospital_phone: str | None) -> Composed:
    t = _TEXT[req.language]
    name = req.patient.first_name.strip()
    where = " · ".join(p for p in (req.department, req.practitioner) if p)
    when = _when(req)
    e = escape

    parts = [
        f"<p>{e(t['greeting'].format(name=name))}</p>",
        f"<p>{e(t['thanks'].format(hospital=hospital))}"
        + (f" {e(t['seen'].format(where=where))}" if where else "")
        + "</p>",
    ]
    if req.follow_up:
        parts.append(f"<h3>{e(t['follow_up'])}</h3><p>{e(req.follow_up)}</p>")
    if req.patient_advice:
        parts.append(f"<h3>{e(t['advice'])}</h3><p>{e(req.patient_advice)}</p>")
    if req.medications:
        items = "".join(f"<li>{e(m.line())}</li>" for m in req.medications)
        parts.append(f"<h3>{e(t['medications'])}</h3><ul>{items}</ul><p>{e(t['medications_note'])}</p>")
    if when:
        parts.append(f"<h3>{e(t['next'])}</h3><p>{e(when)}</p>")
    call = t["call"].format(phone=hospital_phone) if hospital_phone else ""
    parts.append(f"<p><strong>{e(t['worse'].format(call=call))} {e(t['emergency'])}</strong></p>")
    parts.append(f"<p>{e(t['signoff'])}<br>{e(hospital)}</p>")
    html = "\n".join(parts)

    head = t["sms_hello"].format(name=name, hospital=hospital)
    tail = t["sms_worse"].format(call=t["sms_call"].format(phone=hospital_phone) if hospital_phone else "")
    middle = [t["next_sms"].format(when=when) + "."] if when else []
    if req.follow_up:
        room = SMS_MAX - len(head) - len(tail) - sum(len(m) + 1 for m in middle) - 3
        prefix = t["sms_follow_up"].format(text="")
        text = req.follow_up.strip().rstrip(".")
        if len(prefix) + len(text) + 1 > room:
            text = text[: max(0, room - len(prefix) - 2)].rstrip() + "…"
        middle.insert(0, prefix + text + ("" if text.endswith("…") else "."))
    sms = " ".join([head, *middle, tail])

    return Composed(subject=t["subject"].format(hospital=hospital), html=html, sms=sms)


# --- after-call emails: booking confirmation and survey thank-you -------------------------------------
_CALL_TEXT = {
    "en": {
        "greeting": "Hello {name},",
        "booked_subject": "Your appointment at {hospital}: {reference}",
        "moved_subject": "Your appointment has moved: {reference}",
        "cancelled_subject": "Appointment cancelled: {reference}",
        "pending": "We have received your appointment request. The hospital will confirm it shortly.",
        "pending_payment": "Your appointment is reserved. Please complete the M-Pesa payment to confirm it.",
        "approved": "Your appointment is confirmed. Please arrive 15 minutes early.",
        "cancelled": "Your appointment has been cancelled as you asked.",
        "other": "Here are the details of your appointment.",
        "reference": "Reference",
        "when": "When",
        "with": "With",
        "made_by": "You arranged this by phone with {agent}, the hospital's automated assistant.",
        "change": "To change or cancel, call the hospital{call}.",
        "call": " on {phone}",
        "survey_subject": "Thank you for your feedback",
        "survey_thanks": "Thank you for taking a few minutes to tell us about your recent visit. Your feedback "
        "helps us improve care at {hospital}.",
        "survey_concern": "You told us you are not feeling better: a member of our team will call you back.",
        "worse": "If you feel worse, come to the hospital{call}.",
        "emergency": "In an emergency call 999 or 112.",
        "signoff": "Regards,",
    },
    "sw": {
        "greeting": "Habari {name},",
        "booked_subject": "Miadi yako {hospital}: {reference}",
        "moved_subject": "Miadi yako imehamishwa: {reference}",
        "cancelled_subject": "Miadi imefutwa: {reference}",
        "pending": "Tumepokea ombi lako la miadi. Hospitali itaithibitisha hivi karibuni.",
        "pending_payment": "Miadi yako imehifadhiwa. Tafadhali kamilisha malipo ya M-Pesa ili kuithibitisha.",
        "approved": "Miadi yako imethibitishwa. Tafadhali fika dakika 15 mapema.",
        "cancelled": "Miadi yako imefutwa kama ulivyoomba.",
        "other": "Haya ni maelezo ya miadi yako.",
        "reference": "Nambari ya kumbukumbu",
        "when": "Lini",
        "with": "Na",
        "made_by": "Ulipanga hili kwa simu na {agent}, msaidizi wa kiotomatiki wa hospitali.",
        "change": "Kubadilisha au kufuta, piga simu hospitalini{call}.",
        "call": " kwa {phone}",
        "survey_subject": "Asante kwa maoni yako",
        "survey_thanks": "Asante kwa kuchukua dakika chache kutueleza kuhusu ziara yako. Maoni yako yanatusaidia "
        "kuboresha huduma {hospital}.",
        "survey_concern": "Umetueleza kwamba hujisikii vizuri: mmoja wa timu yetu atakupigia simu.",
        "worse": "Ukijisikia vibaya zaidi, njoo hospitalini{call}.",
        "emergency": "Kwa dharura piga 999 au 112.",
        "signoff": "Wako,",
    },
}


def _page(t: dict, name: str, body: list[str], hospital: str, phone: str | None) -> str:
    e = escape
    call = t["call"].format(phone=phone) if phone else ""
    return "\n".join(
        [f"<p>{e(t['greeting'].format(name=name))}</p>", *body,
         f"<p><strong>{e(t['worse'].format(call=call))} {e(t['emergency'])}</strong></p>",
         f"<p>{e(t['signoff'])}<br>{e(hospital)}</p>"]
    )  # fmt: skip


def compose_appointment_email(
    appt, *, first_name: str, lang: str, hospital: str, hospital_phone: str | None, agent: str, changed: str = "booked"
) -> tuple[str, str]:
    """Subject + HTML for a booking made, moved or cancelled on a call. `appt` is a backend Appointment."""
    t, e = _CALL_TEXT.get(lang, _CALL_TEXT["en"]), escape
    local = appt.start_at.astimezone(NAIROBI)
    when = swahili_datetime(local) if lang == "sw" else english_datetime(local)
    status = "cancelled" if appt.status == "cancelled" else appt.status
    subject_key = {"cancelled": "cancelled_subject", "rescheduled": "moved_subject"}.get(
        "cancelled" if status == "cancelled" else changed, "booked_subject"
    )
    call = t["call"].format(phone=hospital_phone) if hospital_phone else ""
    body = [
        f"<p>{e(t.get(status, t['other']))}</p>",
        "<table cellpadding='4'>"
        f"<tr><td><strong>{e(t['reference'])}</strong></td><td>{e(appt.reference or '')}</td></tr>"
        f"<tr><td><strong>{e(t['when'])}</strong></td><td>{e(when)}</td></tr>"
        f"<tr><td><strong>{e(t['with'])}</strong></td><td>{e(appt.doctor_label or '')}</td></tr></table>",
        f"<p>{e(t['made_by'].format(agent=agent))} {e(t['change'].format(call=call))}</p>",
    ]
    subject = t[subject_key].format(hospital=hospital, reference=appt.reference or "")
    return subject, _page(t, first_name, body, hospital, hospital_phone)


def compose_survey_email(
    *, first_name: str, lang: str, hospital: str, hospital_phone: str | None, health_concern: bool
) -> tuple[str, str]:
    t, e = _CALL_TEXT.get(lang, _CALL_TEXT["en"]), escape
    body = [f"<p>{e(t['survey_thanks'].format(hospital=hospital))}</p>"]
    if health_concern:
        body.append(f"<p>{e(t['survey_concern'])}</p>")
    return t["survey_subject"], _page(t, first_name, body, hospital, hospital_phone)
