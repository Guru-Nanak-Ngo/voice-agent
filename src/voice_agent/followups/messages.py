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
