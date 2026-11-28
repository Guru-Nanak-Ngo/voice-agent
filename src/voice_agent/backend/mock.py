"""In-memory fake of the HMS endpoints in docs/backend-requirements.md.

Used for local development and tests until the backend ships these modules.
Demo caller: +254712000003 (Amina Wanjiku, DOB 1985-04-12, prefers Kiswahili). Times are East Africa Time.
"""

from datetime import UTC, date, datetime, time, timedelta, timezone

from voice_agent.backend.client import BackendError, SlotUnavailable
from voice_agent.backend.models import (
    Appointment,
    Department,
    Doctor,
    Feedback,
    FeedbackIn,
    Hold,
    Patient,
    Ref,
    Slot,
)
from voice_agent.ids import ulid

EAT = timezone(timedelta(hours=3), name="EAT")  # Africa/Nairobi, no DST
SLOT_MINUTES = 15
HOLD_MINUTES = 5

DEMO_PATIENT_PHONE = "+254712000003"
DEMO_SURVEY_APPOINTMENT_ID = "01jdr1aaaaaaaaaaaaaaaaaaaa"


class MockBackend:
    def __init__(self) -> None:
        gm = Department(id=ulid(), name="General Medicine")
        derm = Department(id=ulid(), name="Dermatology")
        ortho = Department(id=ulid(), name="Orthopaedics")
        self.departments = [gm, derm, ortho]
        self.doctors = [
            Doctor(id=ulid(), name="Dr. Asha Kaur", department=gm, languages=["en", "sw"]),
            Doctor(id=ulid(), name="Dr. Harpreet Singh", department=derm, languages=["en", "sw"]),
            Doctor(id=ulid(), name="Dr. Brian Otieno", department=ortho, languages=["en", "sw"]),
        ]
        self.patients: dict[str, Patient] = {}
        demo = Patient(
            id=ulid(),
            name="Amina Wanjiku",
            phone=DEMO_PATIENT_PHONE,
            date_of_birth=date(1985, 4, 12),
            gender="female",
            preferred_language="sw",
        )
        self.patients[demo.id] = demo
        self.appointments: dict[str, Appointment] = {}
        self.holds: dict[str, tuple[str, datetime, datetime]] = {}  # id -> (doctor_id, start_at, expires_at)
        self.feedback: dict[str, Feedback] = {}  # appointment_id -> feedback

        visit = datetime.combine(date.today() - timedelta(days=1), time(11, 0), EAT)
        self.appointments[DEMO_SURVEY_APPOINTMENT_ID] = Appointment(
            id=DEMO_SURVEY_APPOINTMENT_ID,
            patient=Ref(id=demo.id, name=demo.name),
            doctor=Ref(id=self.doctors[0].id, name=self.doctors[0].name),
            department=Ref(id=gm.id, name=gm.name),
            start_at=visit,
            end_at=visit + timedelta(minutes=SLOT_MINUTES),
            status="completed",
            source="reception",
        )

    # --- helpers -------------------------------------------------------
    def _doctor(self, doctor_id: str) -> Doctor:
        for d in self.doctors:
            if d.id == doctor_id:
                return d
        raise BackendError(404, "Resource not found.")

    def _appointment(self, appointment_id: str) -> Appointment:
        if appointment_id not in self.appointments:
            raise BackendError(404, "Resource not found.")
        return self.appointments[appointment_id]

    def _taken(self, doctor_id: str, start_at: datetime, *, ignore_hold: str | None = None) -> bool:
        t = datetime.now(UTC)
        for a in self.appointments.values():
            if a.doctor.id == doctor_id and a.start_at == start_at and a.status == "booked":
                return True
        return any(
            hid != ignore_hold and d == doctor_id and s == start_at and exp > t
            for hid, (d, s, exp) in self.holds.items()
        )

    def _consume_hold(self, hold_id: str) -> tuple[str, datetime]:
        hold = self.holds.pop(hold_id, None)
        if hold is None or hold[2] <= datetime.now(UTC):
            raise SlotUnavailable(409, "The hold has expired. Please choose the slot again.")
        return hold[0], hold[1]

    # --- HmsBackend ----------------------------------------------------
    async def find_patients_by_phone(self, phone: str) -> list[Patient]:
        return [p for p in self.patients.values() if p.phone == phone]

    async def register_patient(self, *, name, phone, date_of_birth, preferred_language=None) -> Patient:
        p = Patient(
            id=ulid(), name=name, phone=phone, date_of_birth=date_of_birth, preferred_language=preferred_language
        )
        self.patients[p.id] = p
        return p

    async def list_departments(self) -> list[Department]:
        return list(self.departments)

    async def find_doctors(self, *, department_id=None, search=None) -> list[Doctor]:
        out = self.doctors
        if department_id:
            out = [d for d in out if d.department.id == department_id]
        if search:
            s = search.lower()
            out = [d for d in out if s in d.name.lower() or s in d.department.name.lower()]
        return out

    async def list_slots(self, doctor_id, *, from_date, to_date) -> list[Slot]:
        self._doctor(doctor_id)
        slots, day, now = [], from_date, datetime.now(EAT)
        while day <= to_date:
            if day.weekday() < 6:  # Mon–Sat OPD
                start = datetime.combine(day, time(10, 0), EAT)
                while start.time() < time(13, 0):
                    if start > now and not self._taken(doctor_id, start):
                        slots.append(Slot(start_at=start, end_at=start + timedelta(minutes=SLOT_MINUTES)))
                    start += timedelta(minutes=SLOT_MINUTES)
            day += timedelta(days=1)
        return slots

    async def create_hold(self, *, doctor_id, start_at) -> Hold:
        self._doctor(doctor_id)
        if self._taken(doctor_id, start_at):
            raise SlotUnavailable(409, "That slot is no longer available.")
        hid, exp = ulid(), datetime.now(UTC) + timedelta(minutes=HOLD_MINUTES)
        self.holds[hid] = (doctor_id, start_at, exp)
        return Hold(id=hid, expires_at=exp)

    async def create_appointment(self, *, hold_id, patient_id, reason=None, call_id=None) -> Appointment:
        if patient_id not in self.patients:
            raise BackendError(
                422, "The given data was invalid.", {"patient_id": ["The selected patient_id is invalid."]}
            )
        doctor_id, start_at = self._consume_hold(hold_id)
        doc, pat = self._doctor(doctor_id), self.patients[patient_id]
        appt = Appointment(
            id=ulid(),
            patient=Ref(id=pat.id, name=pat.name),
            doctor=Ref(id=doc.id, name=doc.name),
            department=doc.department,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=SLOT_MINUTES),
            status="booked",
            source="voice_agent",
            reason=reason,
        )
        self.appointments[appt.id] = appt
        return appt

    async def list_upcoming_appointments(self, patient_id) -> list[Appointment]:
        now = datetime.now(UTC)
        return sorted(
            (
                a
                for a in self.appointments.values()
                if a.patient.id == patient_id and a.status == "booked" and a.start_at > now
            ),
            key=lambda a: a.start_at,
        )

    async def get_appointment(self, appointment_id) -> Appointment:
        return self._appointment(appointment_id)

    async def reschedule_appointment(self, appointment_id, *, hold_id) -> Appointment:
        appt = self._appointment(appointment_id)
        doctor_id, start_at = self._consume_hold(hold_id)
        doc = self._doctor(doctor_id)
        updated = appt.model_copy(
            update={
                "doctor": Ref(id=doc.id, name=doc.name),
                "department": doc.department,
                "start_at": start_at,
                "end_at": start_at + timedelta(minutes=SLOT_MINUTES),
            }
        )
        self.appointments[appointment_id] = updated
        return updated

    async def cancel_appointment(self, appointment_id, *, reason=None) -> Appointment:
        appt = self._appointment(appointment_id)
        if appt.status != "booked":
            raise BackendError(422, "Only booked appointments can be cancelled.")
        updated = appt.model_copy(update={"status": "cancelled"})
        self.appointments[appointment_id] = updated
        return updated

    async def submit_feedback(self, appointment_id, feedback: FeedbackIn) -> Feedback:
        self._appointment(appointment_id)
        if appointment_id in self.feedback:
            raise BackendError(409, "Feedback already recorded for this appointment.")
        errors = {
            k: [f"The {k} field must be between 1 and 5."]
            for k in ("overall_rating", "doctor_rating", "wait_time_rating", "cleanliness_rating")
            if (v := getattr(feedback, k)) is not None and not 1 <= v <= 5
        }
        if errors:
            raise BackendError(422, "The given data was invalid.", errors)
        fb = Feedback(id=ulid(), **feedback.model_dump())
        self.feedback[appointment_id] = fb
        return fb
