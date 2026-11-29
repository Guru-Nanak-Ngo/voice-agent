"""Call session models. See docs/agent-api.md."""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

ULID_PATTERN = r"^[0-9a-hjkmnp-tv-z]{26}$"
E164_PATTERN = r"^\+[1-9]\d{7,14}$"


class Purpose(StrEnum):
    BOOKING = "booking"
    SURVEY = "survey"


class Direction(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class Language(StrEnum):
    EN = "en"
    SW = "sw"  # Kiswahili


class SessionStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    ENDED = "ended"


class Outcome(StrEnum):
    COMPLETED = "completed"
    NO_ACTION = "no_action"
    DECLINED = "declined"
    TRANSFERRED = "transferred"
    CALLER_HUNG_UP = "caller_hung_up"
    NOT_CONNECTED = "not_connected"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    FAILED = "failed"


class CallRequest(BaseModel):
    """A call Vinita handles. Outbound calls come from POST /v1/calls; inbound ones are built from the INVITE."""

    purpose: Purpose
    direction: Direction = Direction.OUTBOUND
    patient_phone: str | None = Field(default=None, pattern=E164_PATTERN)
    caller_id: str | None = Field(default=None, max_length=64)  # raw SIP caller ID (inbound)
    patient_id: str | None = Field(default=None, pattern=ULID_PATTERN)
    appointment_id: str | None = Field(default=None, pattern=ULID_PATTERN)
    language: Language | None = None
    reference: str | None = Field(default=None, max_length=64)  # the backend's own id for this call, echoed back
    context: dict[str, Any] = Field(default_factory=dict)

    @field_validator("context")
    @classmethod
    def _context_size(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v)) > 4096:
            raise ValueError("The context may not be greater than 4 KB.")
        return v

    @model_validator(mode="after")
    def _rules(self) -> "CallRequest":
        if self.purpose is Purpose.SURVEY and not self.appointment_id:
            raise ValueError("The appointment_id field is required when purpose is survey.")
        if self.direction is Direction.OUTBOUND and not self.patient_phone:
            raise ValueError("The patient_phone field is required for outbound calls.")
        return self


class PlaceCallRequest(BaseModel):
    """Body of POST /v1/calls (docs/agent-api.md)."""

    purpose: Purpose
    patient_phone: str = Field(description="Kenyan mobile in any common format, e.g. 0712345678 or +254712345678")
    patient_id: str | None = Field(default=None, pattern=ULID_PATTERN)
    appointment_id: str | None = Field(default=None, pattern=ULID_PATTERN)
    language: Language | None = None
    reference: str | None = Field(default=None, max_length=64)
    context: dict[str, Any] = Field(default_factory=dict)

    @field_validator("patient_phone")
    @classmethod
    def _kenyan_mobile(cls, v: str) -> str:
        from voice_agent.telephony.phone import normalize_ke_mobile

        e164 = normalize_ke_mobile(v)
        if not e164:
            raise ValueError("The patient_phone must be a valid Kenyan mobile number, e.g. 0712345678.")
        return e164

    @model_validator(mode="after")
    def _survey_needs_appointment(self) -> "PlaceCallRequest":
        if self.purpose is Purpose.SURVEY and not self.appointment_id:
            raise ValueError("The appointment_id field is required when purpose is survey.")
        return self

    def to_call_request(self) -> CallRequest:
        return CallRequest(direction=Direction.OUTBOUND, **self.model_dump())


class HangupRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


def now() -> datetime:
    return datetime.now(UTC)


@dataclass
class TranscriptLine:
    role: str  # "agent" | "patient"
    text: str
    at: datetime = field(default_factory=now)


@dataclass
class CallSession:
    id: str
    request: CallRequest
    expires_at: datetime
    created_at: datetime = field(default_factory=now)
    status: SessionStatus = SessionStatus.PENDING
    outcome: Outcome | None = None
    language: Language | None = None
    connected_at: datetime | None = None
    ended_at: datetime | None = None
    patient_id: str | None = None
    appointment_ids: list[str] = field(default_factory=list)
    feedback_id: str | None = None
    survey: dict | None = None  # survey answers, sent with session.ended
    contact_email: str | None = None  # an email the caller gave on the call (spelled and confirmed)
    summary: str | None = None
    transcript: list[TranscriptLine] = field(default_factory=list)
    hangup_requested: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self) -> None:
        self.language = self.language or self.request.language
        self.patient_id = self.patient_id or self.request.patient_id

    @property
    def reference(self) -> str | None:
        return self.request.reference

    def public(self) -> dict[str, Any]:
        iso = lambda d: d.isoformat() if d else None  # noqa: E731
        return {
            "session_id": self.id,
            "reference": self.reference,
            "direction": self.request.direction.value,
            "purpose": self.request.purpose.value,
            "status": self.status.value,
            "outcome": self.outcome.value if self.outcome else None,
            "language": self.language.value if self.language else None,
            "created_at": iso(self.created_at),
            "connected_at": iso(self.connected_at),
            "ended_at": iso(self.ended_at),
        }
