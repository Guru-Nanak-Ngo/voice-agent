"""Patient emails (and SMS) through Pingram: discharge follow-ups (once per visit or appointment), booking
confirmations and survey thank-yous after a call, and emails sent by hand from the console."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from voice_agent.followups.messages import compose, compose_appointment_email, compose_survey_email
from voice_agent.followups.models import Channel, FollowUpRequest
from voice_agent.followups.pingram import PingramClient, PingramError
from voice_agent.ids import ulid


class AlreadySent(Exception):
    def __init__(self, result: dict[str, Any]):
        self.result = result


class FollowUpService:
    def __init__(
        self,
        pingram: PingramClient | None,
        *,
        notification_type: str,
        hospital: str,
        hospital_phone: str | None = None,
        email_from_name: str | None = None,
        email_from_address: str | None = None,
        email_reply_to: str | None = None,
        sms_from: str | None = None,
        sms_enabled: bool = True,
        on_email: Callable[[dict[str, Any]], None] | None = None,
    ):
        self._pingram = pingram
        self._type = notification_type
        self._hospital, self._phone = hospital, hospital_phone or None
        self._from_name, self._from_address = email_from_name or hospital, email_from_address or None
        self._reply_to, self._sms_from = email_reply_to or None, sms_from or None
        self._sms_enabled = sms_enabled
        self._on_email = on_email  # e.g. the console's email log
        self._sent: dict[str, dict[str, Any]] = {}  # visit_id -> result (in memory: the backend keeps the record)
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def enabled(self) -> bool:
        return self._pingram is not None

    async def send(self, req: FollowUpRequest) -> dict[str, Any]:
        """Returns the result. Raises AlreadySent when this visit's follow-up already went out."""
        assert self._pingram is not None
        key = req.key
        lock = self._locks.setdefault(key or f"_{ulid()}", asyncio.Lock())
        async with lock:
            if key and (prior := self._sent.get(key)) and prior["delivered"]:
                raise AlreadySent(prior)
            msg = compose(req, hospital=self._hospital, hospital_phone=self._phone)
            channels: dict[str, dict[str, Any]] = {}
            for channel in dict.fromkeys(req.channels):  # keep order, drop repeats
                to = req.address(channel)
                if channel is Channel.SMS and not self._sms_enabled:
                    channels[channel.value] = {"status": "skipped", "reason": "SMS follow-ups are turned off"}
                    continue
                if not to:
                    channels[channel.value] = {"status": "skipped", "reason": f"no patient {_field(channel)}"}
                    continue
                try:
                    if channel is Channel.EMAIL:
                        tracking = await self._pingram.send_email(
                            type=self._type,
                            to=to,
                            subject=msg.subject,
                            html=msg.html,
                            from_name=self._from_name,
                            from_address=self._from_address,
                            reply_to=self._reply_to,
                            schedule=req.send_at,
                        )
                        self._log("followup", to, msg.subject, "scheduled" if req.send_at else "sent", tracking)
                    else:
                        tracking = await self._pingram.send_sms(
                            type=self._type, to=to, message=msg.sms, sender=self._sms_from, schedule=req.send_at
                        )
                    channels[channel.value] = {
                        "status": "scheduled" if req.send_at else "sent",
                        "tracking_id": tracking or None,
                    }
                except PingramError as exc:
                    logger.warning(f"follow-up {channel.value} for {key or 'console'} failed: {exc.message}")
                    if channel is Channel.EMAIL:
                        self._log("followup", to, msg.subject, "failed", error=exc.message)
                    channels[channel.value] = {"status": "failed", "error": exc.message, "error_code": exc.code}
            delivered = any(c["status"] in ("sent", "scheduled") for c in channels.values())
            result = {
                "id": f"fu_{ulid()}",
                "visit_id": req.visit_id,
                "appointment_id": req.appointment_id,
                "patient_id": req.patient.id,
                "language": req.language.value,
                "send_at": req.send_at.isoformat() if req.send_at else None,
                "created_at": datetime.now(UTC).isoformat(),
                "delivered": delivered,
                "channels": channels,
                "sms_text": msg.sms,
            }
            if key:
                self._sent[key] = result
            return result

    # --- single emails (after calls) ----------------------------------------------------------------
    def _log(
        self, kind: str, to: str, subject: str, status: str, tracking: str | None = None, error: str | None = None
    ):
        if self._on_email:
            self._on_email(
                {"kind": kind, "to": to, "subject": subject, "status": status, "tracking_id": tracking or None,
                 "error": error}
            )  # fmt: skip

    async def email(self, *, to: str, subject: str, html: str, kind: str) -> dict[str, Any]:
        assert self._pingram is not None
        try:
            tracking = await self._pingram.send_email(
                type=self._type,
                to=to,
                subject=subject,
                html=html,
                from_name=self._from_name,
                from_address=self._from_address,
                reply_to=self._reply_to,
            )
        except PingramError as exc:
            logger.warning(f"{kind} email failed: {exc.message}")
            self._log(kind, to, subject, "failed", error=exc.message)
            return {"status": "failed", "error": exc.message}
        self._log(kind, to, subject, "sent", tracking)
        return {"status": "sent", "tracking_id": tracking or None}

    async def after_call(self, session, backend, *, agent: str, booking: bool = True, survey: bool = True) -> list:
        """Email the patient what the call did: each appointment booked, moved or cancelled, or a thank-you for a
        survey. Uses the address the caller confirmed on the call, else the one on their record. Never raises."""
        if not self.enabled:
            return []
        sent = []
        lang = session.language.value if session.language else "en"
        try:
            if booking and session.appointment_ids:
                for appt_id in dict.fromkeys(session.appointment_ids):
                    appt = await backend.get_appointment(appt_id)
                    patient = await backend.get_patient(appt.patient_id) if appt.patient_id else None
                    to = session.contact_email or (patient.email if patient else None)
                    if not to:
                        continue
                    first = (patient.first_name if patient else "") or (appt.patient_name or "").split(" ")[0]
                    changed = "rescheduled" if (session.summary or "").startswith("reschedule") else "booked"
                    subject, html = compose_appointment_email(
                        appt, first_name=first, lang=lang, hospital=self._hospital, hospital_phone=self._phone,
                        agent=agent, changed=changed,
                    )  # fmt: skip
                    sent.append(await self.email(to=to, subject=subject, html=html, kind="booking"))
            if survey and session.survey and session.request.appointment_id:
                appt = await backend.get_appointment(session.request.appointment_id)
                patient = await backend.get_patient(appt.patient_id) if appt.patient_id else None
                to = session.contact_email or (patient.email if patient else None)
                if to:
                    first = (patient.first_name if patient else "") or (appt.patient_name or "").split(" ")[0]
                    subject, html = compose_survey_email(
                        first_name=first, lang=lang, hospital=self._hospital, hospital_phone=self._phone,
                        health_concern=bool(session.survey.get("health_concern")),
                    )  # fmt: skip
                    sent.append(await self.email(to=to, subject=subject, html=html, kind="survey"))
        except Exception as exc:  # backend down etc.: the call is over, never fail its ending
            logger.warning(f"{session.id}: after-call email skipped: {exc!r}")
        return sent


def _field(channel: Channel) -> str:
    return "email" if channel is Channel.EMAIL else "phone"
