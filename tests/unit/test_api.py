import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from voice_agent.main import create_app
from voice_agent.sessions.models import SessionStatus

from conftest import AUTH, call_body

WEBHOOK_URL = "http://localhost:8000/api/v1/voice/webhooks"


class FakeUA:
    """Registered SIP phone that never actually dials (calls stay 'pending')."""

    def __init__(self, registered=True):
        import asyncio

        self.registered = asyncio.Event()
        if registered:
            self.registered.set()

    async def run(self):
        import asyncio

        await asyncio.Event().wait()

    async def invite(self, number, **kw):
        import asyncio

        await asyncio.Event().wait()

    async def stop(self):
        pass

    def status(self):
        return {"registered": self.registered.is_set(), "extension": "100101", "active_calls": 0, "last_error": None}


async def no_runner(*a, **k):
    raise AssertionError("no conversation expected")


@pytest.fixture
def webhooks():
    with respx.mock(assert_all_called=False) as router:
        yield router.post(WEBHOOK_URL).mock(return_value=httpx.Response(200))


def _client(settings, ua):
    return TestClient(create_app(settings, call_runner=no_runner, webhook_retry_delays=(), sip_ua=ua))


def test_health_reports_sip_registration(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        r = c.get("/v1/health")
    body = r.json()
    assert r.status_code == 200 and body["success"] is True and body["errors"] is None
    assert body["data"]["sip"]["registered"] is True and body["data"]["sip"]["extension"] == "100101"
    assert len(r.headers["X-Request-Id"]) == 26


def test_place_call_requires_api_key(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        r = c.post("/v1/calls", json=call_body())
    assert r.status_code == 401
    assert r.json() == {"success": False, "message": "Unauthenticated.", "data": None, "meta": {}, "errors": None}


def test_place_call_validates_kenyan_phone_and_survey_appointment(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        bad_phone = c.post("/v1/calls", json=call_body(patient_phone="+14155550100"), headers=AUTH)
        no_appt = c.post("/v1/calls", json=call_body(appointment_id=None), headers=AUTH)
    assert bad_phone.status_code == 422 and "patient_phone" in bad_phone.json()["errors"]
    assert no_appt.status_code == 422 and "appointment_id field is required" in json.dumps(no_appt.json()["errors"])


def test_place_call_dials_and_can_be_hung_up(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        r = c.post("/v1/calls", json=call_body(reference="srv-42", language="sw"), headers=AUTH)
        assert r.status_code == 201, r.text
        data = r.json()["data"]
        assert (
            data["session_id"].startswith("vs_") and data["direction"] == "outbound" and data["reference"] == "srv-42"
        )
        assert data["status"] == SessionStatus.PENDING.value and data["language"] == "sw"
        assert c.get(f"/v1/calls/{data['session_id']}", headers=AUTH).json()["data"]["status"] == "pending"
        assert c.post(f"/v1/calls/{data['session_id']}/hangup", headers=AUTH).status_code == 202
        assert c.get(f"/v1/calls/{data['session_id']}", headers=AUTH).json()["data"]["outcome"] == "no_action"
        assert c.post(f"/v1/calls/{data['session_id']}/hangup", headers=AUTH).status_code == 409
    ended = json.loads(webhooks.calls.last.request.content)
    assert ended["event"] == "session.ended" and ended["reference"] == "srv-42" and ended["direction"] == "outbound"


def test_second_call_to_a_number_already_on_a_call_is_409(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        first = c.post("/v1/calls", json=call_body(), headers=AUTH).json()["data"]
        again = c.post("/v1/calls", json=call_body(patient_phone="+254712000003"), headers=AUTH)  # same number
        assert again.status_code == 409 and again.json()["data"]["session_id"] == first["session_id"]
        assert "already on a call" in again.json()["message"]
        c.post(f"/v1/calls/{first['session_id']}/hangup", headers=AUTH)
        assert c.post("/v1/calls", json=call_body(), headers=AUTH).status_code == 201  # free again once it ended


def test_place_call_when_not_registered_is_503(settings, webhooks):
    with _client(settings, FakeUA(registered=False)) as c:
        r = c.post("/v1/calls", json=call_body(), headers=AUTH)
    assert r.status_code == 503 and "not registered" in r.json()["message"]


def test_unknown_call_is_404(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        assert c.get("/v1/calls/vs_nope", headers=AUTH).status_code == 404


def test_capacity_limit_returns_429(settings, webhooks):
    with _client(settings, FakeUA()) as c:
        for phone in ("0712000003", "0722111222"):  # different numbers: a busy number is a 409, not capacity
            assert c.post("/v1/calls", json=call_body(patient_phone=phone), headers=AUTH).status_code == 201
        assert c.post("/v1/calls", json=call_body(patient_phone="0733444555"), headers=AUTH).status_code == 429
