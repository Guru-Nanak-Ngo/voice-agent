"""HMS backend client. Every call carries X-Request-Id = agent session id (audit trail)."""

from datetime import date, datetime
from typing import Any, Protocol

import httpx

from voice_agent.backend.models import (
    Appointment,
    Department,
    Doctor,
    Feedback,
    FeedbackIn,
    Hold,
    Patient,
    Slot,
)


class BackendError(Exception):
    def __init__(self, status: int, message: str, errors: dict | None = None):
        super().__init__(f"{status} {message}")
        self.status, self.message, self.errors = status, message, errors or {}


class SlotUnavailable(BackendError):
    """409 from holds / appointments: slot taken or hold expired."""


class HmsBackend(Protocol):
    async def find_patients_by_phone(self, phone: str) -> list[Patient]: ...
    async def register_patient(
        self, *, name: str, phone: str, date_of_birth: date, preferred_language: str | None = None
    ) -> Patient: ...
    async def list_departments(self) -> list[Department]: ...
    async def find_doctors(self, *, department_id: str | None = None, search: str | None = None) -> list[Doctor]: ...
    async def list_slots(self, doctor_id: str, *, from_date: date, to_date: date) -> list[Slot]: ...
    async def create_hold(self, *, doctor_id: str, start_at: datetime) -> Hold: ...
    async def create_appointment(
        self, *, hold_id: str, patient_id: str, reason: str | None = None, call_id: str | None = None
    ) -> Appointment: ...
    async def list_upcoming_appointments(self, patient_id: str) -> list[Appointment]: ...
    async def get_appointment(self, appointment_id: str) -> Appointment: ...
    async def reschedule_appointment(self, appointment_id: str, *, hold_id: str) -> Appointment: ...
    async def cancel_appointment(self, appointment_id: str, *, reason: str | None = None) -> Appointment: ...
    async def submit_feedback(self, appointment_id: str, feedback: FeedbackIn) -> Feedback: ...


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
            cls = SlotUnavailable if resp.status_code == 409 else BackendError
            raise cls(resp.status_code, body.get("message", "Error."), body.get("errors"))
        return body.get("data")

    async def find_patients_by_phone(self, phone: str) -> list[Patient]:
        return [Patient(**p) for p in await self._request("GET", "/patients", params={"phone": phone})]

    async def register_patient(self, *, name, phone, date_of_birth, preferred_language=None) -> Patient:
        data = await self._request(
            "POST",
            "/patients",
            json={
                "name": name,
                "phone": phone,
                "date_of_birth": date_of_birth.isoformat(),
                "preferred_language": preferred_language,
                "source": "voice_agent",
            },
        )
        return Patient(**data)

    async def list_departments(self) -> list[Department]:
        return [Department(**d) for d in await self._request("GET", "/departments")]

    async def find_doctors(self, *, department_id=None, search=None) -> list[Doctor]:
        data = await self._request("GET", "/doctors", params={"department_id": department_id, "search": search})
        return [Doctor(**d) for d in data]

    async def list_slots(self, doctor_id, *, from_date, to_date) -> list[Slot]:
        data = await self._request(
            "GET", f"/doctors/{doctor_id}/slots", params={"from": from_date.isoformat(), "to": to_date.isoformat()}
        )
        return [Slot(**s) for s in data]

    async def create_hold(self, *, doctor_id, start_at) -> Hold:
        data = await self._request(
            "POST", "/appointments/holds", json={"doctor_id": doctor_id, "start_at": start_at.isoformat()}
        )
        return Hold(**data)

    async def create_appointment(self, *, hold_id, patient_id, reason=None, call_id=None) -> Appointment:
        data = await self._request(
            "POST",
            "/appointments",
            json={
                "hold_id": hold_id,
                "patient_id": patient_id,
                "reason": reason,
                "source": "voice_agent",
                "call_id": call_id,
            },
        )
        return Appointment(**data)

    async def list_upcoming_appointments(self, patient_id) -> list[Appointment]:
        data = await self._request(
            "GET", "/appointments", params={"patient_id": patient_id, "status": "booked", "from": "today"}
        )
        return [Appointment(**a) for a in data]

    async def get_appointment(self, appointment_id) -> Appointment:
        return Appointment(**await self._request("GET", f"/appointments/{appointment_id}"))

    async def reschedule_appointment(self, appointment_id, *, hold_id) -> Appointment:
        data = await self._request("PATCH", f"/appointments/{appointment_id}", json={"hold_id": hold_id})
        return Appointment(**data)

    async def cancel_appointment(self, appointment_id, *, reason=None) -> Appointment:
        data = await self._request("POST", f"/appointments/{appointment_id}/cancel", json={"reason": reason})
        return Appointment(**data)

    async def submit_feedback(self, appointment_id, feedback: FeedbackIn) -> Feedback:
        data = await self._request(
            "POST", f"/appointments/{appointment_id}/feedback", json=feedback.model_dump(mode="json")
        )
        return Feedback(**data)
