import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from conftest import AUTH, session_body
from voice_agent.events.webhooks import verify
from voice_agent.main import create_app
from voice_agent.sessions.models import Outcome

WEBHOOK_URL = "http://localhost:8000/api/v1/voice/webhooks"


async def fake_runner(websocket, call_data, ctx, settings):
    assert call_data["stream_id"] == "MZ123"
    ctx.session.summary = "Booked."
    ctx.outcome = Outcome.COMPLETED


@pytest.fixture
def webhooks():
    with respx.mock(assert_all_called=False) as router:
        route = router.post(WEBHOOK_URL).mock(return_value=httpx.Response(200))
        yield route


@pytest.fixture
def client(settings, webhooks):
    app = create_app(settings, call_runner=fake_runner, webhook_retry_delays=())
    with TestClient(app) as c:
        yield c


def test_health_is_public_and_enveloped(client):
    r = client.get("/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True and body["errors"] is None
    assert body["data"]["backend_mode"] == "mock"
    assert len(r.headers["X-Request-Id"]) == 26


def test_request_id_is_echoed(client):
    r = client.get("/v1/health", headers={"X-Request-Id": "manual-check-0001"})
    assert r.headers["X-Request-Id"] == "manual-check-0001"


def test_create_session_requires_api_key(client):
    r = client.post("/v1/sessions", json=session_body())
    assert r.status_code == 401
    assert r.json() == {"success": False, "message": "Unauthenticated.", "data": None, "meta": {}, "errors": None}


def test_survey_session_requires_appointment(client):
    r = client.post("/v1/sessions", json=session_body(purpose="survey"), headers=AUTH)
    assert r.status_code == 422
    assert r.json()["message"] == "The given data was invalid."
    assert "appointment_id field is required" in json.dumps(r.json()["errors"])


def test_invalid_phone_is_rejected(client):
    r = client.post("/v1/sessions", json=session_body(patient_phone="98000"), headers=AUTH)
    assert r.status_code == 422
    assert "patient_phone" in r.json()["errors"]


def test_create_and_get_session(client):
    r = client.post("/v1/sessions", json=session_body(), headers=AUTH)
    assert r.status_code == 201
    data = r.json()["data"]
    assert data["session_id"].startswith("vs_")
    assert data["stream_url"].startswith(f"wss://agent.test/v1/media/{data['session_id']}?token=")
    g = client.get(f"/v1/sessions/{data['session_id']}", headers=AUTH)
    assert g.json()["data"]["status"] == "pending"


def test_unknown_session_is_404(client):
    r = client.get("/v1/sessions/vs_nope", headers=AUTH)
    assert r.status_code == 404 and r.json()["message"] == "Resource not found."


def test_capacity_limit_returns_429(client):
    for _ in range(2):
        assert client.post("/v1/sessions", json=session_body(), headers=AUTH).status_code == 201
    assert client.post("/v1/sessions", json=session_body(), headers=AUTH).status_code == 429


def test_hangup_pending_session_ends_it_and_sends_webhook(client, webhooks):
    sid = client.post("/v1/sessions", json=session_body(), headers=AUTH).json()["data"]["session_id"]
    assert client.post(f"/v1/sessions/{sid}/hangup", headers=AUTH).status_code == 202
    assert client.get(f"/v1/sessions/{sid}", headers=AUTH).json()["data"]["outcome"] == "no_action"
    assert client.post(f"/v1/sessions/{sid}/hangup", headers=AUTH).status_code == 409
    assert webhooks.calls.last.request.headers["X-Voice-Event"] == "session.ended"


def _twilio_handshake(ws):
    ws.send_text(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
    ws.send_text(json.dumps({"event": "start", "start": {"streamSid": "MZ123", "callSid": "CA123"}}))


def test_media_rejects_bad_token(client):
    sid = client.post("/v1/sessions", json=session_body(), headers=AUTH).json()["data"]["session_id"]
    with client.websocket_connect(f"/v1/media/{sid}?token=wrong") as ws, pytest.raises(WebSocketDisconnect) as e:
        ws.receive_text()
    assert e.value.code == 4401


def test_media_rejects_provider_mismatch(client):
    url = client.post("/v1/sessions", json=session_body(provider="exotel"), headers=AUTH).json()["data"]["stream_url"]
    with client.websocket_connect(url.removeprefix("wss://agent.test")) as ws:
        _twilio_handshake(ws)
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
    assert e.value.code == 4409


def test_full_call_lifecycle_sends_signed_webhooks(client, webhooks, settings):
    data = client.post("/v1/sessions", json=session_body(), headers=AUTH).json()["data"]
    path = data["stream_url"].removeprefix("wss://agent.test")
    with client.websocket_connect(path) as ws:
        _twilio_handshake(ws)
    session = client.get(f"/v1/sessions/{data['session_id']}", headers=AUTH).json()["data"]
    assert session["status"] == "ended" and session["outcome"] == "completed"

    events = [c.request for c in webhooks.calls]
    assert [r.headers["X-Voice-Event"] for r in events] == ["session.started", "session.ended"]
    ended = events[-1]
    assert verify(
        "test-webhook-secret", ended.headers["X-Voice-Timestamp"], ended.content, ended.headers["X-Voice-Signature"]
    )
    body = json.loads(ended.content)
    assert body["data"]["outcome"] == "completed" and body["data"]["summary"] == "Booked."
    assert ended.headers["X-Request-Id"] == data["session_id"]

    # token is single use
    with client.websocket_connect(path) as ws, pytest.raises(WebSocketDisconnect) as e:
        ws.receive_text()
    assert e.value.code == 4401
