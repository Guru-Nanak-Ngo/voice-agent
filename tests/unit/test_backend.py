"""HMS backend client against the real API shapes (backend@600859a), and the in-memory stand-in."""

from datetime import date, datetime, timedelta

import httpx
import pytest
import respx

from voice_agent.backend import BackendError, FeedbackUnsupported, HttpBackend, MockBackend, SlotUnavailable
from voice_agent.backend.client import NAIROBI, nairobi_today
from voice_agent.backend.mock import DEMO_PATIENT_PHONE, DEMO_SURVEY_APPOINTMENT_ID
from voice_agent.backend.models import Appointment, FeedbackIn

BASE = "http://hms.test/api/v1"


def env(data, status=200, message="OK", errors=None):
    return httpx.Response(
        status, json={"success": status < 400, "message": message, "data": data, "meta": {}, "errors": errors}
    )


PATIENT = {
    "id": "01jdx2m4k6p8r0t2v4w6y8z0a2", "patient_no": "GNH-000123", "first_name": "Wanjiku", "last_name": "Kamau",
    "other_names": None, "full_name": "Wanjiku Kamau", "gender": "female", "date_of_birth": "1990-04-12", "age": 36,
    "phone": "254712345678", "registration_status": "provisional", "source": "staff",
}  # fmt: skip
APPOINTMENT = {
    "id": "01je0aaaaaaaaaaaaaaaaaaaaa", "reference": "APT-7K3QX9",
    "status": {"value": "pending", "label": "Awaiting approval"},
    "start_at": "2026-11-30T09:00:00+03:00", "end_at": "2026-11-30T09:20:00+03:00",
    "visit_type": {"value": "new", "label": "New consultation"}, "reason": "Fever", "channel": "staff",
    "patient": {"id": PATIENT["id"], "patient_no": "GNH-000123", "full_name": "Wanjiku Kamau",
                "phone": "254712345678", "registration_status": "provisional"},
    "department": {"slug": "general-opd", "name": "General OPD"},
    "practitioner": {"id": "01jdyaaaaaaaaaaaaaaaaaaaaa", "name": "Dr. Asha Kaur"},
    "fee": {"amount": 0, "currency": "KES", "payment_status": "not_required", "payment_due_at": None},
}  # fmt: skip


@pytest.fixture
async def hms():
    async with httpx.AsyncClient() as client:
        yield HttpBackend(client, base_url="http://hms.test/", token="tok", request_id="vs_abc12345")


def test_appointment_parses_the_real_resource():
    a = Appointment.from_api(APPOINTMENT)
    assert (a.reference, a.status, a.status_label) == ("APT-7K3QX9", "pending", "Awaiting approval")
    assert (a.patient_name, a.practitioner_name, a.department.slug) == ("Wanjiku Kamau", "Dr. Asha Kaur", "general-opd")
    assert a.doctor_label == "Dr. Asha Kaur" and a.payment_status == "not_required"
    no_doctor = Appointment.from_api({**APPOINTMENT, "practitioner": None})
    assert no_doctor.doctor_label == "General OPD"


@respx.mock
async def test_find_by_phone_searches_and_keeps_exact_matches(hms):
    other = {**PATIENT, "id": "01jdx2m4k6p8r0t2v4w6y8z0zz", "phone": "254712345670"}  # q search is fuzzy
    route = respx.get(f"{BASE}/patients").mock(return_value=env([PATIENT, other]))
    found = await hms.find_patients_by_phone("+254712345678")
    assert [p.id for p in found] == [PATIENT["id"]]
    req = route.calls.last.request
    assert req.url.params["q"] == "0712345678"
    assert req.headers["Authorization"] == "Bearer tok" and req.headers["X-Request-Id"] == "vs_abc12345"


@respx.mock
async def test_register_creates_provisional_patient_and_reuses_duplicates(hms):
    route = respx.post(f"{BASE}/patients").mock(return_value=env(PATIENT, 201))
    p = await hms.register_patient(
        first_name="Wanjiku", last_name="Kamau", phone="+254712345678", date_of_birth=date(1990, 4, 12)
    )
    body = route.calls.last.request.content
    assert p.registration_status == "provisional" and b'"phone":"0712345678"' in body and b'"source":"staff"' in body
    respx.post(f"{BASE}/patients").mock(
        return_value=env(
            None,
            409,
            "A patient with the same first name, phone and date of birth is already registered.",
            {"existing_patient_id": [PATIENT["id"]], "existing_patient_no": ["GNH-000123"]},
        )
    )
    respx.get(f"{BASE}/patients/{PATIENT['id']}").mock(return_value=env(PATIENT))
    again = await hms.register_patient(
        first_name="Wanjiku", last_name="Kamau", phone="0712345678", date_of_birth=date(1990, 4, 12)
    )
    assert again.id == PATIENT["id"]


@respx.mock
async def test_availability_flattens_days_and_prefers_practitioner(hms):
    def slot(start, end, remaining):
        return {"start": start, "end": end, "remaining": remaining}

    days = {
        "timezone": "Africa/Nairobi",
        "days": [
            {"date": "2026-11-30", "slots": [slot("2026-11-30T08:00:00+03:00", "2026-11-30T08:20:00+03:00", 2)]},
            {"date": "2026-12-01", "slots": [slot("2026-12-01T08:20:00+03:00", "2026-12-01T08:40:00+03:00", 1)]},
        ],
    }
    route = respx.get(f"{BASE}/availability").mock(return_value=env(days))
    slots = await hms.availability(
        practitioner_id="01jdy", department="general-opd", date_from=date(2026, 11, 30), date_to=date(2026, 12, 6)
    )
    assert [s.start_at.isoformat() for s in slots] == ["2026-11-30T08:00:00+03:00", "2026-12-01T08:20:00+03:00"]
    params = route.calls.last.request.url.params
    assert params["practitioner"] == "01jdy" and "department" not in params and params["date_to"] == "2026-12-06"


@respx.mock
async def test_book_sends_real_fields_and_maps_409(hms):
    route = respx.post(f"{BASE}/appointments").mock(return_value=env(APPOINTMENT, 201, "Appointment booked."))
    a = await hms.book_appointment(
        patient_id=PATIENT["id"],
        start_at=datetime(2026, 11, 30, 9, tzinfo=NAIROBI),
        department="general-opd",
        reason="Fever",
        staff_notes="via Vinita",
    )
    sent = route.calls.last.request.content
    assert a.status == "pending" and b'"department":"general-opd"' in sent
    assert b'"start_at":"2026-11-30T09:00:00+03:00"' in sent
    respx.post(f"{BASE}/appointments").mock(
        return_value=env(None, 409, "This time slot is no longer available. Please choose another time.")
    )
    with pytest.raises(SlotUnavailable):
        await hms.book_appointment(
            patient_id=PATIENT["id"], start_at=datetime(2026, 11, 30, 9, tzinfo=NAIROBI), practitioner_id="01jdy"
        )


@respx.mock
async def test_upcoming_cancel_reschedule_and_recent(hms):
    up = respx.get(f"{BASE}/appointments").mock(return_value=env([APPOINTMENT]))
    assert len(await hms.upcoming_appointments(PATIENT["id"])) == 1
    p = up.calls.last.request.url.params
    assert p["patient"] == PATIENT["id"] and p["status"] == "pending_payment,pending,approved"
    assert p["from"] == nairobi_today().isoformat()

    cancel = respx.post(f"{BASE}/appointments/{APPOINTMENT['id']}/cancel").mock(
        return_value=env({**APPOINTMENT, "status": {"value": "cancelled", "label": "Cancelled"}})
    )
    assert (await hms.cancel_appointment(APPOINTMENT["id"], reason="Feeling better")).status == "cancelled"
    assert b'"reason":"Feeling better"' in cancel.calls.last.request.content

    respx.post(f"{BASE}/appointments/{APPOINTMENT['id']}/reschedule").mock(return_value=env(APPOINTMENT))
    await hms.reschedule_appointment(APPOINTMENT["id"], start_at=datetime(2026, 12, 1, 10, tzinfo=NAIROBI))

    recent = respx.get(f"{BASE}/appointments").mock(return_value=env([APPOINTMENT]))
    await hms.recent_completed_appointments(days=14)
    rp = recent.calls.last.request.url.params
    assert rp["status"] == "completed" and rp["direction"] == "desc" and rp["to"] == nairobi_today().isoformat()


@respx.mock
async def test_feedback_endpoint_missing_is_reported_not_fatal(hms):
    respx.post(f"{BASE}/appointments/{APPOINTMENT['id']}/feedback").mock(
        return_value=env(None, 404, "Resource not found.")
    )
    with pytest.raises(FeedbackUnsupported):
        await hms.submit_feedback(APPOINTMENT["id"], FeedbackIn(overall_rating=4))


# --- in-memory stand-in --------------------------------------------------------
async def test_mock_books_pending_with_reference_and_blocks_double_booking():
    hms = MockBackend()
    patient = (await hms.find_patients_by_phone(DEMO_PATIENT_PHONE))[0]
    doctor = (await hms.list_practitioners(department="general-opd"))[0]
    day = nairobi_today() + timedelta(days=1)
    slot = (await hms.availability(practitioner_id=doctor.id, date_from=day, date_to=day + timedelta(days=6)))[0]
    appt = await hms.book_appointment(patient_id=patient.id, start_at=slot.start_at, practitioner_id=doctor.id)
    assert appt.status == "pending" and appt.reference.startswith("APT-")
    with pytest.raises(SlotUnavailable):
        await hms.book_appointment(patient_id=patient.id, start_at=slot.start_at, practitioner_id=doctor.id)
    other = await hms.book_appointment(patient_id=patient.id, start_at=slot.start_at, department="general-opd")
    assert other.practitioner_id != doctor.id  # "any doctor": the clinic's other doctor takes the same time
    assert {a.id for a in await hms.upcoming_appointments(patient.id)} == {appt.id, other.id}


async def test_mock_registration_duplicates_cancel_rules_and_survey_list():
    hms = MockBackend()
    p1 = await hms.register_patient(
        first_name="Kevin", last_name="Mwangi", phone="0722000111", date_of_birth=date(2001, 7, 9)
    )
    p2 = await hms.register_patient(
        first_name="kevin", last_name="M", phone="+254722000111", date_of_birth=date(2001, 7, 9)
    )
    assert p1.id == p2.id and p1.registration_status == "provisional" and p1.phone == "254722000111"
    with pytest.raises(BackendError) as e:
        await hms.cancel_appointment(DEMO_SURVEY_APPOINTMENT_ID, reason="x")
    assert e.value.status == 422  # completed visits can't be cancelled
    recent = await hms.recent_completed_appointments()
    assert recent[0].id == DEMO_SURVEY_APPOINTMENT_ID and all(a.status == "completed" for a in recent)
    await hms.submit_feedback(DEMO_SURVEY_APPOINTMENT_ID, FeedbackIn(overall_rating=4))
    with pytest.raises(BackendError) as e:
        await hms.submit_feedback(DEMO_SURVEY_APPOINTMENT_ID, FeedbackIn(overall_rating=4))
    assert e.value.status == 409
