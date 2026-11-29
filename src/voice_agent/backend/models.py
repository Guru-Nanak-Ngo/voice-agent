"""Backend resource shapes, mirroring the HMS API (backend/docs: patients, departments-schedules, appointments)."""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel


class Patient(BaseModel):
    id: str
    patient_no: str | None = None
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    phone: str | None = None  # backend stores M-Pesa format, 2547XXXXXXXX
    email: str | None = None
    date_of_birth: date | None = None
    gender: str | None = None
    registration_status: str | None = None  # provisional | registered


class Department(BaseModel):
    slug: str
    name: str


class Practitioner(BaseModel):
    id: str
    name: str
    specialty: str | None = None
    department: Department | None = None


class Slot(BaseModel):
    start_at: datetime
    end_at: datetime
    remaining: int = 1


class Appointment(BaseModel):
    id: str
    reference: str | None = None
    status: str  # pending_payment | pending | approved | checked_in | in_progress | completed | cancelled | ...
    status_label: str | None = None
    start_at: datetime
    end_at: datetime | None = None
    reason: str | None = None
    channel: str | None = None
    patient_id: str | None = None
    patient_name: str | None = None
    patient_phone: str | None = None
    department: Department | None = None
    practitioner_id: str | None = None
    practitioner_name: str | None = None
    fee_amount: float = 0
    fee_currency: str = "KES"
    payment_status: str | None = None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> "Appointment":
        status = d.get("status") or {}
        patient, practitioner, fee = d.get("patient") or {}, d.get("practitioner") or {}, d.get("fee") or {}
        dept = d.get("department")
        return cls(
            id=d["id"],
            reference=d.get("reference"),
            status=status.get("value") if isinstance(status, dict) else status,
            status_label=status.get("label") if isinstance(status, dict) else None,
            start_at=d["start_at"],
            end_at=d.get("end_at"),
            reason=d.get("reason"),
            channel=d.get("channel"),
            patient_id=patient.get("id"),
            patient_name=patient.get("full_name"),
            patient_phone=patient.get("phone"),
            department=Department(**dept) if isinstance(dept, dict) and dept.get("slug") else None,
            practitioner_id=practitioner.get("id"),
            practitioner_name=practitioner.get("name"),
            fee_amount=float(fee.get("amount") or 0),
            fee_currency=fee.get("currency") or "KES",
            payment_status=fee.get("payment_status"),
        )

    @property
    def doctor_label(self) -> str:
        return self.practitioner_name or (self.department.name if self.department else "the clinic")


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
