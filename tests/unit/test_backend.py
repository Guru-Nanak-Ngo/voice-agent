from datetime import date, timedelta

import httpx
import pytest
import respx

from voice_agent.backend import BackendError, HttpBackend, MockBackend, SlotUnavailable
from voice_agent.backend.mock import DEMO_PATIENT_PHONE, DEMO_SURVEY_APPOINTMENT_ID
from voice_agent.backend.models import FeedbackIn


async def test_mock_hold_prevents_double_booking():
    hms = MockBackend()
    patient = (await hms.find_patients_by_phone(DEMO_PATIENT_PHONE))[0]
    doctor = hms.doctors[0]
    slot = (
        await hms.list_slots(
            doctor.id, from_date=date.today() + timedelta(days=1), to_date=date.today() + timedelta(days=7)
        )
    )[0]
    hold = await hms.create_hold(doctor_id=doctor.id, start_at=slot.start_at)
    with pytest.raises(SlotUnavailable):
        await hms.create_hold(doctor_id=doctor.id, start_at=slot.start_at)
    appt = await hms.create_appointment(hold_id=hold.id, patient_id=patient.id)
    assert appt.status == "booked" and appt.start_at == slot.start_at
    with pytest.raises(SlotUnavailable):
        await hms.create_appointment(hold_id=hold.id, patient_id=patient.id)  # hold consumed
    assert [a.id for a in await hms.list_upcoming_appointments(patient.id)] == [appt.id]


async def test_mock_feedback_once_per_appointment_and_validated():
    hms = MockBackend()
    with pytest.raises(BackendError) as e:
        await hms.submit_feedback(DEMO_SURVEY_APPOINTMENT_ID, FeedbackIn(overall_rating=9))
    assert e.value.status == 422
    await hms.submit_feedback(DEMO_SURVEY_APPOINTMENT_ID, FeedbackIn(overall_rating=4))
    with pytest.raises(BackendError) as e:
        await hms.submit_feedback(DEMO_SURVEY_APPOINTMENT_ID, FeedbackIn(overall_rating=4))
    assert e.value.status == 409


@respx.mock
async def test_http_backend_sends_conventions_and_parses_envelope():
    route = respx.get("http://hms.test/api/v1/patients").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "message": "OK",
                "meta": {},
                "errors": None,
                "data": [{"id": "01jdq5w8m3x1y7z2k9p4r6t0vb", "name": "Gurpreet Kaur", "phone": "+919800000003"}],
            },
        )
    )
    async with httpx.AsyncClient() as client:
        hms = HttpBackend(client, base_url="http://hms.test/", token="tok", request_id="vs_abc12345")
        patients = await hms.find_patients_by_phone("+919800000003")
    assert patients[0].name == "Gurpreet Kaur"
    req = route.calls.last.request
    assert req.url.params["phone"] == "+919800000003"
    assert req.headers["Authorization"] == "Bearer tok"
    assert req.headers["X-Request-Id"] == "vs_abc12345"
    assert req.headers["Accept"] == "application/json"


@respx.mock
async def test_http_backend_maps_409_to_slot_unavailable():
    respx.post("http://hms.test/api/v1/appointments/holds").mock(
        return_value=httpx.Response(
            409, json={"success": False, "message": "Slot taken.", "data": None, "meta": {}, "errors": None}
        )
    )
    async with httpx.AsyncClient() as client:
        hms = HttpBackend(client, base_url="http://hms.test", token="t", request_id="vs_abc12345")
        with pytest.raises(SlotUnavailable) as e:
            from datetime import datetime

            await hms.create_hold(doctor_id="d", start_at=datetime(2026, 12, 2, 10, 30))
    assert e.value.message == "Slot taken."
