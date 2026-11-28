"""Backend resource shapes the agent relies on. Contract: docs/backend-requirements.md."""

from datetime import date, datetime

from pydantic import BaseModel


class Ref(BaseModel):
    id: str
    name: str


class Patient(BaseModel):
    id: str
    name: str
    phone: str
    date_of_birth: date | None = None
    gender: str | None = None
    preferred_language: str | None = None
    voice_calls_consent: bool = True


class Department(Ref):
    pass


class Doctor(BaseModel):
    id: str
    name: str
    department: Ref
    languages: list[str] = []


class Slot(BaseModel):
    start_at: datetime
    end_at: datetime


class Hold(BaseModel):
    id: str
    expires_at: datetime


class Appointment(BaseModel):
    id: str
    patient: Ref
    doctor: Ref
    department: Ref
    start_at: datetime
    end_at: datetime
    status: str
    source: str | None = None
    reason: str | None = None


class FeedbackIn(BaseModel):
    overall_rating: int
    doctor_rating: int | None = None
    wait_time_rating: int | None = None
    cleanliness_rating: int | None = None
    comment: str | None = None
    health_concern: bool = False
    channel: str = "voice"
    call_id: str | None = None
    language: str | None = None


class Feedback(FeedbackIn):
    id: str
