"""Discharge follow-ups: wording, the Pingram calls, and POST /v1/followups."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from voice_agent.followups.messages import SMS_MAX, compose
from voice_agent.followups.models import FollowUpRequest
from voice_agent.main import create_app

from conftest import AUTH
from test_api import FakeUA, no_runner

PINGRAM = "https://api.pingram.io"
VISIT_ID = "01jh0aaaaaaaaaaaaaaaaaaaaa"


def body(**overrides) -> dict:
    b = {
        "visit_id": VISIT_ID,
        "visit_no": "V-000042",
        "patient": {"first_name": "Wanjiku", "full_name": "Wanjiku Kamau", "phone": "0712 345 678",
                    "email": "wanjiku@example.com"},
        "department": "General OPD",
        "practitioner": "Dr. Asha Kaur",
        "follow_up": "Review in 3 days if not improving.",
        "patient_advice": "Drink plenty of fluids.",
        "medications": [{"name": "Paracetamol", "dose": "1 g", "route": "oral", "frequency": "three times daily",
                         "duration": "3 days"}],
        "next_appointment": {"reference": "APT-7K3QX9", "start_at": "2026-12-03T09:00:00+03:00",
                             "with": "Dr. Asha Kaur"},
    }  # fmt: skip
    b.update(overrides)
    return b


def test_email_has_full_instructions_and_sms_stays_short_and_private():
    msg = compose(FollowUpRequest(**body()), hospital="Guru Nanak Hospital", hospital_phone="0700 000 000")
    assert "Review in 3 days" in msg.html and "Paracetamol 1 g oral" in msg.html and "999 or 112" in msg.html
    assert "Thursday 3 December, 9:00 am (Dr. Asha Kaur, APT-7K3QX9)" in msg.html
    assert "Wanjiku" in msg.sms and "Review in 3 days" in msg.sms and "999/112" in msg.sms
    assert "Paracetamol" not in msg.sms and "fluids" not in msg.sms  # SMS: no medicines or advice
    assert "call 0700 000 000" in msg.sms


def test_kiswahili_wording_and_html_escaping_and_long_sms_trimmed():
    req = FollowUpRequest(**body(language="sw", follow_up="Rudi <b>baada</b> ya siku 3. " + "x" * 600))
    msg = compose(req, hospital="Guru Nanak Hospital", hospital_phone=None)
    assert msg.subject.startswith("Baada ya ziara yako") and "Habari Wanjiku" in msg.sms
    assert "Alhamisi, tarehe 3 Desemba, saa tatu asubuhi" in msg.sms
    assert "&lt;b&gt;baada&lt;/b&gt;" in msg.html and "<b>" not in msg.html
    assert len(msg.sms) <= SMS_MAX and "…" in msg.sms and "Dharura: 999/112" in msg.sms


def test_request_validation():
    with pytest.raises(ValueError, match="Kenyan mobile"):
        FollowUpRequest(**body(patient={"first_name": "A", "phone": "12345"}))
    with pytest.raises(ValueError, match="email or phone"):
        FollowUpRequest(**body(patient={"first_name": "A", "phone": "0712345678"}, channels=["email"]))
    past = FollowUpRequest(**body(send_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat()))
    assert past.send_at is None  # a time already passed means "send now"
    assert FollowUpRequest(**body()).patient.phone == "+254712345678"


@pytest.fixture
def app_client(settings):
    settings.pingram_api_key = SecretStr("pingram_sk_test")
    settings.hospital_phone = "0700 000 000"
    settings.followup_sms_enabled = True
    with respx.mock(assert_all_called=False) as router:
        router.post("http://localhost:8000/api/v1/voice/webhooks").mock(return_value=httpx.Response(200))
        app = create_app(settings, call_runner=no_runner, webhook_retry_delays=(), sip_ua=FakeUA())
        with TestClient(app) as c:
            yield c, router


def test_post_followup_sends_email_and_sms_once(app_client):
    c, router = app_client
    email = router.post(f"{PINGRAM}/email").mock(return_value=httpx.Response(200, json={"trackingId": "t-mail"}))
    sms = router.post(f"{PINGRAM}/sms").mock(return_value=httpx.Response(200, json={"trackingId": "t-sms"}))
    send_at = (datetime.now(UTC) + timedelta(hours=12)).replace(microsecond=0)
    r = c.post("/v1/followups", headers=AUTH, json=body(send_at=send_at.isoformat()))
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["channels"] == {
        "email": {"status": "scheduled", "tracking_id": "t-mail"},
        "sms": {"status": "scheduled", "tracking_id": "t-sms"},
    }
    sent_mail = json.loads(email.calls.last.request.content)
    sent_sms = json.loads(sms.calls.last.request.content)
    assert email.calls.last.request.headers["Authorization"] == "Bearer pingram_sk_test"
    assert sent_mail["type"] == "discharge_followup" and sent_mail["to"] == "wanjiku@example.com"
    assert sent_mail["fromName"] == "Guru Nanak Hospital" and sent_mail["schedule"] == send_at.isoformat()
    assert sent_sms["to"] == "+254712345678" and "Wanjiku" in sent_sms["message"] and "from" not in sent_sms

    again = c.post("/v1/followups", headers=AUTH, json=body())
    assert again.status_code == 409 and again.json()["data"]["id"] == data["id"]
    assert email.call_count == 1 and sms.call_count == 1


def test_partial_failure_still_delivers_and_total_failure_is_502(app_client):
    c, router = app_client
    router.post(f"{PINGRAM}/email").mock(return_value=httpx.Response(200, json={"trackingId": "t-mail"}))
    router.post(f"{PINGRAM}/sms").mock(
        return_value=httpx.Response(400, json={"error": {"code": "INVALID_NUMBER", "message": "Unsupported country"}})
    )
    r = c.post("/v1/followups", headers=AUTH, json=body())
    assert r.status_code == 201
    assert r.json()["data"]["channels"]["sms"] == {
        "status": "failed", "error": "Unsupported country", "error_code": "INVALID_NUMBER"
    }  # fmt: skip

    other = body(visit_id="01jh0bbbbbbbbbbbbbbbbbbbbb", channels=["sms"])
    r = c.post("/v1/followups", headers=AUTH, json=other)
    assert r.status_code == 502 and r.json()["data"]["delivered"] is False
    retry = c.post("/v1/followups", headers=AUTH, json=other)  # nothing went out, so a retry is allowed
    assert retry.status_code == 502


def test_followups_need_auth_and_config(settings):
    with TestClient(create_app(settings, call_runner=no_runner, webhook_retry_delays=(), sip_ua=FakeUA())) as c:
        assert c.post("/v1/followups", json=body()).status_code == 401
        r = c.post("/v1/followups", headers=AUTH, json=body())
        assert r.status_code == 503 and "PINGRAM_API_KEY" in r.json()["message"]
        assert c.get("/v1/health").json()["data"]["followups"] is False


def test_sms_off_by_default_is_skipped_and_email_still_sent(settings):
    settings.pingram_api_key = SecretStr("pingram_sk_test")
    with respx.mock(assert_all_called=False) as router:
        router.post("http://localhost:8000/api/v1/voice/webhooks").mock(return_value=httpx.Response(200))
        router.post(f"{PINGRAM}/email").mock(return_value=httpx.Response(200, json={"trackingId": "t-mail"}))
        sms = router.post(f"{PINGRAM}/sms").mock(return_value=httpx.Response(200, json={"trackingId": "t-sms"}))
        app = create_app(settings, call_runner=no_runner, webhook_retry_delays=(), sip_ua=FakeUA())
        with TestClient(app) as c:
            r = c.post("/v1/followups", headers=AUTH, json=body())
    assert r.status_code == 201
    assert r.json()["data"]["channels"]["sms"] == {"status": "skipped", "reason": "SMS follow-ups are turned off"}
    assert r.json()["data"]["channels"]["email"]["status"] == "sent" and sms.call_count == 0
