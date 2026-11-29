"""Per-call state shared by flow handlers (stored in flow_manager.state["ctx"])."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from voice_agent.backend.client import HmsBackend
from voice_agent.backend.models import Appointment, Department, Patient, Practitioner, Slot
from voice_agent.events.webhooks import WebhookSender
from voice_agent.sessions.models import CallSession, Language, Outcome


@dataclass
class SurveyAnswers:
    overall_rating: int | None = None
    doctor_rating: int | None = None
    wait_time_rating: int | None = None
    cleanliness_rating: int | None = None
    comment: str | None = None
    is_complaint: bool = False
    health_concern: bool = False


@dataclass
class CallContext:
    session: CallSession
    backend: HmsBackend
    events: WebhookSender
    patient: Patient | None = None
    candidates: list[Patient] = field(default_factory=list)
    verify_attempts: int = 0
    intent: str | None = None  # book | reschedule | cancel
    doctor: Practitioner | None = None  # a specific doctor...
    department: Department | None = None  # ...or any doctor in this department
    visit_reason: str | None = None
    offered_slots: list[Slot] = field(default_factory=list)
    chosen_start: datetime | None = None  # the slot the caller picked (booked on their 'yes')
    upcoming: list[Appointment] = field(default_factory=list)
    selected: Appointment | None = None
    survey: SurveyAnswers = field(default_factory=SurveyAnswers)
    outcome: Outcome | None = None
    agent_name: str = "Vinita"
    emergency: bool = False  # set once an emergency was detected (triage or report_emergency)
    ending: bool = False  # the goodbye step has started
    email_enabled: bool = False  # after-call emails are on (Pingram configured): offer one if none on file
    survey_visit: dict | None = None  # doctor + visit date, said only after the patient confirmed who they are
    transfer_targets: dict[str, str] = field(default_factory=dict)  # target name -> SIP extension
    pending_transfer: str | None = None  # target to transfer to once Vinita has finished speaking
    console: Any = None  # ConsoleBus for the developer console, or None
    caller_turns: int = 0  # final caller transcripts so far
    node_entry_turns: int = 0  # caller_turns when the current flow step began

    @property
    def lang(self) -> str:
        return (self.session.language or Language.EN).value
