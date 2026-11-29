"""HMS backend client (Guru-Nanak-Ngo/backend, /api/v1). Every request carries X-Request-Id = agent session id.

Endpoints and fields follow backend/docs/{patients,departments-schedules,appointments}.md and the request
validation classes (checked against backend@600859a).
"""

from datetime import date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx

from voice_agent.backend.models import Appointment, Department, Feedback, FeedbackIn, Patient, Practitioner, Slot
from voice_agent.telephony.phone import normalize_ke_mobile

NAIROBI = ZoneInfo("Africa/Nairobi")
UPCOMING_STATUSES = "pending_payment,pending,approved"


class BackendError(Exception):
    def __init__(self, status: int, message: str, errors: dict | None = None):
        super().__init__(f"{status} {message}")
        self.status, self.message, self.errors = status, message, errors or {}


class SlotUnavailable(BackendError):
    """409 on booking/rescheduling: the slot was taken, or the patient already has an appointment then."""


class FeedbackUnsupported(BackendError):
    """The backend has no feedback endpoint yet (404/405): the survey answers travel in the session.ended webhook."""


class HmsBackend(Protocol):
    async def find_patients_by_phone(self, phone: str) -> list[Patient]: ...
    async def register_patient(
        self, *, first_name: str, last_name: str, phone: str, date_of_birth: date | None
    ) -> Patient: ...
    async def get_patient(self, patient_id: str) -> Patient: ...
    async def list_departments(self) -> list[Department]: ...
    async def list_practitioners(self, *, department: str | None = None) -> list[Practitioner]: ...
    async def availability(
        self, *, practitioner_id: str | None = None, department: str | None = None, date_from: date, date_to: date
    ) -> list[Slot]: ...
    async def book_appointment(
        self,
        *,
        patient_id: str,
        start_at: datetime,
        practitioner_id: str | None = None,
        department: str | None = None,
        reason: str | None = None,
        staff_notes: str | None = None,
    ) -> Appointment: ...
    async def upcoming_appointments(self, patient_id: str) -> list[Appointment]: ...
    async def recent_completed_appointments(self, *, days: int = 14) -> list[Appointment]: ...
    async def get_appointment(self, appointment_id: str) -> Appointment: ...
    async def reschedule_appointment(
        self, appointment_id: str, *, start_at: datetime, practitioner_id: str | None = None, reason: str | None = None
    ) -> Appointment: ...
    async def cancel_appointment(self, appointment_id: str, *, reason: str) -> Appointment: ...
    async def submit_feedback(self, appointment_id: str, feedback: FeedbackIn) -> Feedback: ...


def nairobi_today() -> date:
    return datetime.now(NAIROBI).date()


def same_phone(a: str | None, b: str | None) -> bool:
    na, nb = normalize_ke_mobile(a), normalize_ke_mobile(b)
    return bool(na) and na == nb


def local_phone(phone: str) -> str:
    """'+254712345678' -> '0712345678' (the backend accepts any Kenyan format)."""
    e164 = normalize_ke_mobile(phone)
    return "0" + e164[4:] if e164 else phone


class HttpBackend:
    def __init__(self, client: httpx.AsyncClient, *, base_url: str, token: str, request_id: str):
        self._client = client
        self._base = base_url.rstrip("/") + "/api/v1"
        self._headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Request-Id": request_id,
        }

    async def _request(self, method: str, path: str, *, params: dict | None = None, json: Any = None) -> Any:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        resp = await self._client.request(
            method, self._base + path, params=params, json=json, headers=self._headers, timeout=10.0
        )
        try:
            body = resp.json()
        except ValueError:
            body = {"message": resp.text[:200]}
        if resp.status_code >= 400 or not body.get("success", False):
            raise BackendError(resp.status_code, body.get("message", "Error."), body.get("errors"))
        return body.get("data")

    # --- patients ------------------------------------------------------------
    async def find_patients_by_phone(self, phone: str) -> list[Patient]:
        data = await self._request("GET", "/patients", params={"q": local_phone(phone), "per_page": 20})
        return [Patient(**p) for p in data if same_phone(p.get("phone"), phone)]

    async def register_patient(self, *, first_name, last_name, phone, date_of_birth) -> Patient:
        """Creates a provisional record (KYC is completed at reception). A duplicate returns the existing one."""
        body = {
            "first_name": first_name,
            "last_name": last_name,
            "phone": local_phone(phone),
            "date_of_birth": date_of_birth.isoformat() if date_of_birth else None,
            "source": "staff",
        }
        try:
            return Patient(**await self._request("POST", "/patients", json=body))
        except BackendError as exc:
            existing = (exc.errors.get("existing_patient_id") or [None])[0]
            if exc.status == 409 and existing:
                return Patient(**await self._request("GET", f"/patients/{existing}"))
            raise

    async def get_patient(self, patient_id: str) -> Patient:
        return Patient(**await self._request("GET", f"/patients/{patient_id}"))

    # --- departments, practitioners, availability ----------------------------
    async def list_departments(self) -> list[Department]:
        data = await self._request("GET", "/departments", params={"active_only": 1, "per_page": 100})
        return [Department(slug=d["slug"], name=d["name"]) for d in data]

    async def list_practitioners(self, *, department=None) -> list[Practitioner]:
        data = await self._request(
            "GET", "/practitioners", params={"active_only": 1, "department": department, "per_page": 100}
        )
        return [
            Practitioner(
                id=p["id"],
                name=p["name"],
                specialty=p.get("specialty"),
                department=Department(**p["department"]) if p.get("department") else None,
            )
            for p in data
        ]

    async def availability(self, *, practitioner_id=None, department=None, date_from, date_to) -> list[Slot]:
        data = await self._request(
            "GET",
            "/availability",
            params={
                "practitioner": practitioner_id,
                "department": None if practitioner_id else department,
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
            },
        )
        return [
            Slot(start_at=s["start"], end_at=s["end"], remaining=s.get("remaining", 1))
            for day in data.get("days", [])
            for s in day.get("slots", [])
        ]

    # --- appointments ------------------------------------------------------------
    async def book_appointment(
        self, *, patient_id, start_at, practitioner_id=None, department=None, reason=None, staff_notes=None
    ) -> Appointment:
        body = {
            "patient_id": patient_id,
            "practitioner": practitioner_id,
            "department": None if practitioner_id else department,
            "start_at": start_at.isoformat(),
            "visit_type": "new",
            "reason": reason,
            "staff_notes": staff_notes,
        }
        try:
            return Appointment.from_api(await self._request("POST", "/appointments", json=body))
        except BackendError as exc:
            raise (SlotUnavailable(exc.status, exc.message, exc.errors) if exc.status == 409 else exc) from None

    async def upcoming_appointments(self, patient_id) -> list[Appointment]:
        data = await self._request(
            "GET",
            "/appointments",
            params={"patient": patient_id, "status": UPCOMING_STATUSES, "from": nairobi_today().isoformat()},
        )
        return [Appointment.from_api(a) for a in data]

    async def recent_completed_appointments(self, *, days=14) -> list[Appointment]:
        today = nairobi_today()
        data = await self._request(
            "GET",
            "/appointments",
            params={
                "status": "completed",
                "from": (today - timedelta(days=days)).isoformat(),
                "to": today.isoformat(),
                "direction": "desc",
                "per_page": 100,
            },
        )
        return [Appointment.from_api(a) for a in data]

    async def get_appointment(self, appointment_id) -> Appointment:
        return Appointment.from_api(await self._request("GET", f"/appointments/{appointment_id}"))

    async def reschedule_appointment(self, appointment_id, *, start_at, practitioner_id=None, reason=None):
        body = {"start_at": start_at.isoformat(), "practitioner": practitioner_id, "reason": reason}
        try:
            return Appointment.from_api(
                await self._request("POST", f"/appointments/{appointment_id}/reschedule", json=body)
            )
        except BackendError as exc:
            raise (SlotUnavailable(exc.status, exc.message, exc.errors) if exc.status == 409 else exc) from None

    async def cancel_appointment(self, appointment_id, *, reason) -> Appointment:
        data = await self._request("POST", f"/appointments/{appointment_id}/cancel", json={"reason": reason})
        return Appointment.from_api(data)

    # --- survey ------------------------------------------------------------------
    async def submit_feedback(self, appointment_id, feedback: FeedbackIn) -> Feedback:
        """Proposed endpoint (docs/backend-requirements.md); the backend doesn't have it yet."""
        try:
            data = await self._request(
                "POST", f"/appointments/{appointment_id}/feedback", json=feedback.model_dump(mode="json")
            )
        except BackendError as exc:
            if exc.status in (404, 405):
                raise FeedbackUnsupported(exc.status, exc.message) from None
            raise
        return Feedback(**data)
