"""POST /v1/followups: the backend asks Vinita to send a discharge follow-up (docs/followups.md)."""

import re
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator, model_validator

from voice_agent.sessions.models import ULID_PATTERN, Language
from voice_agent.telephony.phone import normalize_ke_mobile

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Channel(StrEnum):
    EMAIL = "email"
    SMS = "sms"


class FollowUpPatient(BaseModel):
    id: str | None = Field(default=None, pattern=ULID_PATTERN)
    first_name: str = Field(min_length=1, max_length=100)
    full_name: str | None = Field(default=None, max_length=200)
    phone: str | None = None
    email: str | None = Field(default=None, max_length=254)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if not v:
            return None
        v = v.strip()
        if not _EMAIL.match(v):
            raise ValueError("The email must be a valid email address.")
        return v

    @field_validator("phone")
    @classmethod
    def _kenyan_mobile(cls, v: str | None) -> str | None:
        if not v:
            return None
        e164 = normalize_ke_mobile(v)
        if not e164:
            raise ValueError("The phone must be a valid Kenyan mobile number, e.g. 0712345678.")
        return e164


class Medication(BaseModel):
    name: str = Field(max_length=200)
    dose: str | None = Field(default=None, max_length=100)
    route: str | None = Field(default=None, max_length=100)
    frequency: str | None = Field(default=None, max_length=100)
    duration: str | None = Field(default=None, max_length=100)

    def line(self) -> str:
        return " ".join(p for p in (self.name, self.dose, self.route, self.frequency, self.duration) if p)


class NextAppointment(BaseModel):
    reference: str | None = Field(default=None, max_length=32)
    start_at: datetime
    with_: str | None = Field(default=None, alias="with", max_length=200)


class FollowUpRequest(BaseModel):
    # One follow-up per visit (or per appointment, when sent from the console). Both optional for a one-off email.
    visit_id: str | None = Field(default=None, pattern=ULID_PATTERN)
    appointment_id: str | None = Field(default=None, pattern=ULID_PATTERN)
    visit_no: str | None = Field(default=None, max_length=32)
    patient: FollowUpPatient
    department: str | None = Field(default=None, max_length=200)
    practitioner: str | None = Field(default=None, max_length=200)
    discharged_at: datetime | None = None
    # From the doctor's signed consultation notes (final_notes), sent as written
    follow_up: str | None = Field(default=None, max_length=1000)
    patient_advice: str | None = Field(default=None, max_length=2000)
    medications: list[Medication] = Field(default_factory=list, max_length=30)
    next_appointment: NextAppointment | None = None
    language: Language = Language.EN
    channels: list[Channel] = Field(default_factory=lambda: [Channel.EMAIL, Channel.SMS], min_length=1)
    # Optional: Pingram delivers at this time (e.g. the morning after discharge). Omit to send now.
    send_at: datetime | None = None

    @field_validator("send_at")
    @classmethod
    def _future_with_zone(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if v.tzinfo is None:
            raise ValueError("The send_at must include a timezone offset, e.g. 2026-11-30T09:00:00+03:00.")
        return None if v <= datetime.now(UTC) else v

    @model_validator(mode="after")
    def _reachable(self) -> "FollowUpRequest":
        if not any(self.address(c) for c in self.channels):
            raise ValueError("The patient needs an email or phone for the requested channels.")
        return self

    @property
    def key(self) -> str | None:
        return self.visit_id or self.appointment_id

    def address(self, channel: Channel) -> str | None:
        return self.patient.email if channel is Channel.EMAIL else self.patient.phone
