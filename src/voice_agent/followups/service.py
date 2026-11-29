"""Sends a discharge follow-up by email and/or SMS through Pingram, once per visit."""

import asyncio
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from voice_agent.followups.messages import compose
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
    ):
        self._pingram = pingram
        self._type = notification_type
        self._hospital, self._phone = hospital, hospital_phone or None
        self._from_name, self._from_address = email_from_name or hospital, email_from_address or None
        self._reply_to, self._sms_from = email_reply_to or None, sms_from or None
        self._sms_enabled = sms_enabled
        self._sent: dict[str, dict[str, Any]] = {}  # visit_id -> result (in memory: the backend keeps the record)
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def enabled(self) -> bool:
        return self._pingram is not None

    async def send(self, req: FollowUpRequest) -> dict[str, Any]:
        """Returns the result. Raises AlreadySent when this visit's follow-up already went out."""
        assert self._pingram is not None
        lock = self._locks.setdefault(req.visit_id, asyncio.Lock())
        async with lock:
            if (prior := self._sent.get(req.visit_id)) and prior["delivered"]:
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
                    else:
                        tracking = await self._pingram.send_sms(
                            type=self._type, to=to, message=msg.sms, sender=self._sms_from, schedule=req.send_at
                        )
                    channels[channel.value] = {
                        "status": "scheduled" if req.send_at else "sent",
                        "tracking_id": tracking or None,
                    }
                except PingramError as exc:
                    logger.warning(f"follow-up {channel.value} for visit {req.visit_id} failed: {exc.message}")
                    channels[channel.value] = {"status": "failed", "error": exc.message, "error_code": exc.code}
            delivered = any(c["status"] in ("sent", "scheduled") for c in channels.values())
            result = {
                "id": f"fu_{ulid()}",
                "visit_id": req.visit_id,
                "patient_id": req.patient.id,
                "language": req.language.value,
                "send_at": req.send_at.isoformat() if req.send_at else None,
                "created_at": datetime.now(UTC).isoformat(),
                "delivered": delivered,
                "channels": channels,
                "sms_text": msg.sms,
            }
            self._sent[req.visit_id] = result
            return result


def _field(channel: Channel) -> str:
    return "email" if channel is Channel.EMAIL else "phone"
