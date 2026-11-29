"""In-memory stand-in for the HMS API, behaving like the real one (backend@600859a).

Used for tests and local development (BACKEND_MODE=mock). Same rules as the real backend where Vinita
depends on them: provisional registration with duplicate detection (first name + phone + DOB), 20-minute
slots per practitioner, bookings start `pending` (approval on) with an APT- reference, 409 when a slot is
taken, cancel needs a reason, completed visits for the survey list. Departments match production.
"""

import random
import string
from datetime import date, datetime, time, timedelta

from voice_agent.backend.client import NAIROBI, BackendError, SlotUnavailable, nairobi_today, same_phone
from voice_agent.backend.models import Appointment, Department, Feedback, FeedbackIn, Patient, Practitioner, Slot
from voice_agent.ids import ulid
from voice_agent.telephony.phone import normalize_ke_mobile

SLOT_MINUTES = 20
OPD_START, OPD_END = time(8, 0), time(16, 0)
DEMO_PATIENT_PHONE = "+254712000003"
DEMO_SURVEY_APPOINTMENT_ID = "01jdr1aaaaaaaaaaaaaaaaaaaa"


def _msisdn(phone: str) -> str:
    return (normalize_ke_mobile(phone) or phone).lstrip("+")


def _reference() -> str:
    return "APT-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))


class MockBackend:
    def __init__(self) -> None:
        d = {
            s: Department(slug=s, name=n)
            for s, n in [
                ("general-opd", "General OPD"),
                ("paediatrics", "Paediatrics"),
                ("maternity-anc", "Maternity & ANC"),
                ("dental-clinic", "Dental Clinic"),
                ("eye-clinic", "Eye Clinic"),
                ("ent", "ENT"),
                ("physiotherapy", "Physiotherapy"),
            ]
        }
        self.departments = list(d.values())
        self.practitioners = [
            Practitioner(id=ulid(), name="Dr. Asha Kaur", specialty="General Practice", department=d["general-opd"]),
            Practitioner(id=ulid(), name="Dr. John Mwangi", specialty="General Practice", department=d["general-opd"]),
            Practitioner(id=ulid(), name="Dr. Grace Wambui", specialty="Paediatrics", department=d["paediatrics"]),
            Practitioner(id=ulid(), name="Dr. Harpreet Singh", specialty="Dentistry", department=d["dental-clinic"]),
        ]
        self.patients: dict[str, Patient] = {}
        self.appointments: dict[str, Appointment] = {}
        self.feedback: dict[str, Feedback] = {}

        amina = self._add_patient(
            "Amina", "Wanjiku", DEMO_PATIENT_PHONE, date(1985, 4, 12), "registered", email="amina.wanjiku@example.com"
        )  # fictional
        juma = self._add_patient("Juma", "Hassan", "+254722111222", date(1979, 2, 1), "registered")
        mary = self._add_patient("Mary", "Achieng", "+254733444555", date(1992, 9, 30), "registered")
        today = nairobi_today()  # recent completed visits: post-visit survey candidates
        for appt_id, patient, doctor, days_ago, hour in [
            (DEMO_SURVEY_APPOINTMENT_ID, amina, self.practitioners[0], 1, 11),
            (ulid(), juma, self.practitioners[1], 2, 9),
            (ulid(), mary, self.practitioners[2], 3, 14),
        ]:
            start = datetime.combine(today - timedelta(days=days_ago), time(hour, 0), NAIROBI)
            self.appointments[appt_id] = self._appointment(appt_id, patient, doctor, start, "completed", "Completed")

    # --- helpers -----------------------------------------------------------------
    def _add_patient(self, first, last, phone, dob, status="provisional", email=None) -> Patient:
        p = Patient(
            id=ulid(),
            patient_no=f"GNH-{len(self.patients) + 1:06d}",
            first_name=first,
            last_name=last,
            full_name=f"{first} {last}",
            phone=_msisdn(phone),
            email=email,
            date_of_birth=dob,
            registration_status=status,
        )
        self.patients[p.id] = p
        return p

    @staticmethod
    def _appointment(appt_id, patient, doctor, start, status, label, reason=None) -> Appointment:
        return Appointment(
            id=appt_id,
            reference=_reference(),
            status=status,
            status_label=label,
            start_at=start,
            end_at=start + timedelta(minutes=SLOT_MINUTES),
            reason=reason,
            channel="staff",
            patient_id=patient.id,
            patient_name=patient.full_name,
            patient_phone=patient.phone,
            department=doctor.department,
            practitioner_id=doctor.id,
            practitioner_name=doctor.name,
            payment_status="not_required",
        )

    def _practitioner(self, pid: str) -> Practitioner:
        for p in self.practitioners:
            if p.id == pid:
                return p
        raise BackendError(
            422, "The given data was invalid.", {"practitioner": ["The selected practitioner is invalid."]}
        )

    def _appt(self, appointment_id: str) -> Appointment:
        if appointment_id not in self.appointments:
            raise BackendError(404, "Resource not found.")
        return self.appointments[appointment_id]

    @staticmethod
    def _holds_slot(a: Appointment) -> bool:
        return a.status in ("pending_payment", "pending", "approved", "checked_in", "in_progress")

    def _taken(self, practitioner_id: str, start: datetime, ignore: str | None = None) -> bool:
        return any(
            a.id != ignore and a.practitioner_id == practitioner_id and a.start_at == start and self._holds_slot(a)
            for a in self.appointments.values()
        )

    def _free_practitioner(self, department: str | None, start: datetime) -> Practitioner | None:
        for p in self.practitioners:
            if p.department and p.department.slug == department and not self._taken(p.id, start):
                return p
        return None

    # --- HmsBackend --------------------------------------------------------------
    async def find_patients_by_phone(self, phone: str) -> list[Patient]:
        return [p for p in self.patients.values() if same_phone(p.phone, phone)]

    async def register_patient(self, *, first_name, last_name, phone, date_of_birth) -> Patient:
        for p in self.patients.values():  # backend duplicate guard: first name + phone + DOB -> existing record
            same_name = p.first_name.lower() == first_name.lower()
            if same_name and same_phone(p.phone, phone) and p.date_of_birth == date_of_birth:
                return p
        return self._add_patient(first_name, last_name, phone, date_of_birth)

    async def get_patient(self, patient_id) -> Patient:
        if patient_id not in self.patients:
            raise BackendError(404, "Resource not found.")
        return self.patients[patient_id]

    async def list_departments(self) -> list[Department]:
        return list(self.departments)

    async def list_practitioners(self, *, department=None) -> list[Practitioner]:
        return [p for p in self.practitioners if not department or (p.department and p.department.slug == department)]

    async def availability(self, *, practitioner_id=None, department=None, date_from, date_to) -> list[Slot]:
        if practitioner_id:
            doctors = [self._practitioner(practitioner_id)]
        else:
            doctors = await self.list_practitioners(department=department)
        now, slots, day = datetime.now(NAIROBI), [], date_from
        while day <= date_to:
            if day.weekday() < 6:  # Mon-Sat
                t = datetime.combine(day, OPD_START, NAIROBI)
                while t.time() < OPD_END:
                    free = [d for d in doctors if not self._taken(d.id, t)]
                    if t > now + timedelta(minutes=30) and free:
                        slots.append(Slot(start_at=t, end_at=t + timedelta(minutes=SLOT_MINUTES), remaining=len(free)))
                    t += timedelta(minutes=SLOT_MINUTES)
            day += timedelta(days=1)
        return slots

    async def book_appointment(
        self, *, patient_id, start_at, practitioner_id=None, department=None, reason=None, staff_notes=None
    ) -> Appointment:
        if patient_id not in self.patients:
            raise BackendError(
                422, "The given data was invalid.", {"patient_id": ["The selected patient id is invalid."]}
            )
        doctor = (
            self._practitioner(practitioner_id) if practitioner_id else self._free_practitioner(department, start_at)
        )
        if doctor is None or self._taken(doctor.id, start_at):
            raise SlotUnavailable(409, "This time slot is no longer available. Please choose another time.")
        patient = self.patients[patient_id]
        appt = self._appointment(ulid(), patient, doctor, start_at, "pending", "Awaiting approval", reason)
        self.appointments[appt.id] = appt
        return appt

    async def upcoming_appointments(self, patient_id) -> list[Appointment]:
        today = nairobi_today()
        upcoming = [
            a
            for a in self.appointments.values()
            if a.patient_id == patient_id
            and a.status in ("pending_payment", "pending", "approved")
            and a.start_at.date() >= today
        ]
        return sorted(upcoming, key=lambda a: a.start_at)

    async def recent_completed_appointments(self, *, days=14) -> list[Appointment]:
        since = nairobi_today() - timedelta(days=days)
        done = [a for a in self.appointments.values() if a.status == "completed" and a.start_at.date() >= since]
        return sorted(done, key=lambda a: a.start_at, reverse=True)

    async def get_appointment(self, appointment_id) -> Appointment:
        return self._appt(appointment_id)

    async def reschedule_appointment(self, appointment_id, *, start_at, practitioner_id=None, reason=None):
        appt = self._appt(appointment_id)
        if appt.status not in ("pending_payment", "pending", "approved"):
            raise BackendError(422, f"Cannot reschedule an appointment that is {appt.status}.")
        if start_at == appt.start_at:
            raise BackendError(422, "Choose a different time to reschedule.")
        doctor = self._practitioner(practitioner_id or appt.practitioner_id)
        if self._taken(doctor.id, start_at, ignore=appt.id):
            raise SlotUnavailable(409, "This time slot is no longer available. Please choose another time.")
        updated = appt.model_copy(
            update={
                "start_at": start_at,
                "end_at": start_at + timedelta(minutes=SLOT_MINUTES),
                "practitioner_id": doctor.id,
                "practitioner_name": doctor.name,
            }
        )
        self.appointments[appointment_id] = updated
        return updated

    async def cancel_appointment(self, appointment_id, *, reason) -> Appointment:
        appt = self._appt(appointment_id)
        if not reason:
            raise BackendError(422, "The given data was invalid.", {"reason": ["The reason field is required."]})
        if appt.status not in ("pending_payment", "pending", "approved", "checked_in"):
            raise BackendError(422, f"Cannot cancel an appointment that is {appt.status}.")
        updated = appt.model_copy(update={"status": "cancelled", "status_label": "Cancelled"})
        self.appointments[appointment_id] = updated
        return updated

    async def submit_feedback(self, appointment_id, feedback: FeedbackIn) -> Feedback:
        self._appt(appointment_id)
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
