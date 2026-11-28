import os

import httpx
import pytest

os.environ.setdefault("AGENT_API_KEY", "test-agent-key")
os.environ.setdefault("VOICE_WEBHOOK_SECRET", "test-webhook-secret")

from voice_agent.backend.mock import DEMO_PATIENT_PHONE, DEMO_SURVEY_APPOINTMENT_ID  # noqa: E402
from voice_agent.config import Settings  # noqa: E402
from voice_agent.ids import ulid  # noqa: E402
from voice_agent.sessions.models import CallSession, CreateSessionRequest, now  # noqa: E402

API_KEY = "test-agent-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture
def settings() -> Settings:
    return Settings(
        agent_api_key=API_KEY,
        voice_webhook_secret="test-webhook-secret",
        backend_mode="mock",
        public_ws_base_url="wss://agent.test",
        max_concurrent_sessions=2,
        _env_file=None,
    )


class RecordingEvents:
    """Stand-in for WebhookSender in flow tests."""

    def __init__(self, status: int = 200):
        self.sent: list[tuple[str, dict]] = []
        self.status = status

    async def send(self, event, session, data):
        self.sent.append((event, data))
        return httpx.Response(self.status)

    def events(self) -> list[str]:
        return [e for e, _ in self.sent]


class FakeFlowManager:
    def __init__(self, ctx):
        self.state = {"ctx": ctx}


def make_session(purpose="booking", **overrides) -> CallSession:
    body = {
        "purpose": purpose,
        "direction": "inbound" if purpose == "booking" else "outbound",
        "provider": "twilio",
        "call_id": ulid(),
        "patient_phone": DEMO_PATIENT_PHONE,
    }
    if purpose == "survey":
        body["appointment_id"] = DEMO_SURVEY_APPOINTMENT_ID
    body.update(overrides)
    return CallSession(id="vs_test", request=CreateSessionRequest(**body), token_hash="", expires_at=now())


def session_body(**overrides) -> dict:
    body = {
        "purpose": "booking",
        "direction": "inbound",
        "provider": "twilio",
        "call_id": ulid(),
        "patient_phone": DEMO_PATIENT_PHONE,
    }
    body.update(overrides)
    return body
