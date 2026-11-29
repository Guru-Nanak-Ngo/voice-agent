"""Developer console: event bus, pipeline taps, live stream auth, browser test calls."""

import asyncio

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    FunctionCallInProgressFrame,
    FunctionCallResultFrame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    TTSTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from starlette.websockets import WebSocketDisconnect

from voice_agent.backend.mock import MockBackend
from voice_agent.console.bus import ConsoleBus
from voice_agent.flows.context import CallContext
from voice_agent.main import create_app
from voice_agent.pipeline.processors import ConsoleTap
from voice_agent.sessions.models import Outcome

from conftest import AUTH, RecordingEvents, make_session
from test_api import FakeUA, no_runner


def test_bus_history_and_subscribers():
    bus = ConsoleBus()
    q = bus.subscribe()
    bus.publish("vs_1", "patient.final", text="Habari", extra={"when": object()})
    assert q.get_nowait()["text"] == "Habari" and bus.history()[0]["type"] == "patient.final"
    assert isinstance(bus.history()[0]["extra"]["when"], str)  # non-JSON values are stringified
    bus.unsubscribe(q)
    ConsoleBus(enabled=False).publish("vs_1", "x")  # disabled bus is a no-op


async def test_taps_publish_speech_and_tool_calls():
    bus = ConsoleBus()
    ctx = CallContext(session=make_session(), backend=MockBackend(), events=RecordingEvents(), console=bus)
    tin, tout = ConsoleTap(ctx, side="in"), ConsoleTap(ctx, side="out")
    pushed = []

    async def capture(frame, direction=FrameDirection.DOWNSTREAM):
        pushed.append(frame)

    tin.push_frame = tout.push_frame = capture
    tin._check_started = tout._check_started = lambda frame: True  # processors aren't started in this unit test
    down = FrameDirection.DOWNSTREAM
    for f in (InterimTranscriptionFrame("Nata", "u", "t"), TranscriptionFrame("Nataka miadi", "u", "t")):
        await tin.process_frame(f, down)
    call = FunctionCallInProgressFrame("find_slots", "c1", {"preferred_date": "2026-12-01"})
    for f in (
        TTSTextFrame("Sawa,", "word"),
        call,
        call,
        FunctionCallResultFrame("find_slots", "c1", {}, {"slots": []}),
        BotStoppedSpeakingFrame(),
    ):
        await tout.process_frame(f, down)
    types = [e["type"] for e in bus.history()]
    assert types == ["patient.interim", "patient.final", "agent.text", "tool.call", "tool.result", "agent.stopped"]
    assert len(pushed) == 7  # every frame (2 in + 5 out) still passes through


@pytest.fixture
def webhooks():
    with respx.mock(assert_all_called=False) as router:
        yield router.post("http://localhost:8000/api/v1/voice/webhooks").mock(return_value=httpx.Response(200))


def _client(settings, runner=None):
    async def default_runner(transport, ctx, s, *, sample_rate):
        ctx.outcome = Outcome.COMPLETED

    return TestClient(
        create_app(settings, call_runner=runner or default_runner, webhook_retry_delays=(), sip_ua=FakeUA())
    )


def test_console_disabled_by_default(settings, webhooks):
    with _client(settings) as c:
        assert c.get("/console").status_code == 404
        with c.websocket_connect("/v1/console/stream") as ws, pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_stream_requires_api_key_then_sends_snapshot(settings, webhooks):
    settings.console_enabled = True
    with _client(settings) as c:
        assert c.get("/console").status_code == 200
        with c.websocket_connect("/v1/console/stream") as ws:
            ws.send_json({"api_key": "wrong"})
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        c.app.state.console.publish("vs_x", "call.created", purpose="booking")
        with c.websocket_connect("/v1/console/stream") as ws:
            ws.send_json({"api_key": "test-agent-key"})
            snap = ws.receive_json()
            assert snap["type"] == "snapshot" and snap["sip"]["registered"] is True
            assert snap["events"][-1]["type"] == "call.created"


def test_browser_call_runs_a_conversation_and_streams_it(settings, webhooks):
    settings.console_enabled = True
    seen = {}

    async def runner(transport, ctx, s, *, sample_rate):
        seen["phone"], seen["purpose"] = ctx.session.request.patient_phone, ctx.session.request.purpose.value
        ctx.console.publish(ctx.session.id, "agent.text", text="Habari, mimi ni Vinita.")
        ctx.outcome = Outcome.COMPLETED

    class FakeConn:
        async def disconnect(self):
            pass

    async def fake_answer(offer, *, stun_url):
        return FakeConn(), "v=0\r\nanswer\r\n"

    with _client(settings, runner) as c:
        c.app.state.calls._answer = fake_answer
        c.app.state.calls._transport_factory = lambda conn: "transport"
        r = c.post(
            "/v1/console/webrtc",
            headers=AUTH,
            json={"sdp": "v=0\r\noffer-from-browser\r\n", "purpose": "booking", "patient_phone": "0712 000 003"},
        )
        assert r.status_code == 200, r.text
        sid = r.json()["data"]["session_id"]
        assert r.json()["data"]["sdp"].startswith("v=0")
        for _ in range(100):
            if c.get(f"/v1/calls/{sid}", headers=AUTH).json()["data"]["status"] == "ended":
                break
            asyncio.run(asyncio.sleep(0.01))
        types = [e["type"] for e in c.app.state.console.history() if e["session_id"] == sid]
    assert seen == {"phone": "+254712000003", "purpose": "booking"}
    assert types == ["call.created", "call.active", "agent.text", "call.ended"]


def test_browser_call_needs_api_key(settings, webhooks):
    settings.console_enabled = True
    with _client(settings) as c:
        assert c.post("/v1/console/webrtc", json={"sdp": "v=0 offer-from-browser"}).status_code == 401


async def test_audio_levels_are_ephemeral_and_per_80ms_of_audio():
    import numpy as np
    from pipecat.frames.frames import InputAudioRawFrame, TTSAudioRawFrame

    from voice_agent.pipeline.processors import AudioLevelTap

    bus = ConsoleBus()
    q = bus.subscribe()
    ctx = CallContext(session=make_session(), backend=MockBackend(), events=RecordingEvents(), console=bus)
    caller, agent = AudioLevelTap(ctx, side="caller"), AudioLevelTap(ctx, side="agent")
    for tap in (caller, agent):
        tap.push_frame = lambda *a, **k: asyncio.sleep(0)
        tap._check_started = lambda frame: True
    loud = (np.sin(np.linspace(0, 200, 320)) * 12000).astype(np.int16).tobytes()  # 20 ms at 16 kHz
    for _ in range(8):  # 160 ms of caller audio -> 2 levels
        await caller.process_frame(InputAudioRawFrame(loud, 16000, 1), FrameDirection.DOWNSTREAM)
    await agent.process_frame(
        TTSAudioRawFrame(b"\x00\x00" * 1280, 16000, 1), FrameDirection.DOWNSTREAM
    )  # 80 ms silence
    levels = [q.get_nowait() for _ in range(q.qsize())]
    assert [(e["side"], e["level"] > 0.3) for e in levels] == [("caller", True), ("caller", True), ("agent", False)]
    assert bus.history() == []  # never stored


def test_survey_dropdown_lists_recent_completed_visits(settings, webhooks):
    settings.console_enabled = True
    with _client(settings) as c:
        assert c.get("/v1/console/appointments").status_code == 401
        r = c.get("/v1/console/appointments", headers=AUTH)
    visits = r.json()["data"]
    assert r.status_code == 200 and len(visits) == 3
    first = visits[0]
    assert first["reference"].startswith("APT-") and first["patient_name"] == "Amina Wanjiku"
    assert first["patient_phone"] == "+254712000003" and first["with"] == "Dr. Asha Kaur"
    assert visits == sorted(visits, key=lambda v: v["start_at"], reverse=True)


def test_console_signs_itself_in_only_for_this_machine(settings):
    settings.console_enabled = True
    app = create_app(settings, call_runner=no_runner, webhook_retry_delays=(), sip_ua=FakeUA())
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        assert "window.VINITA_KEY = " in c.get("/console").text  # local browser: no key prompt
        assert "window.VINITA_KEY = " not in c.get("/console", headers={"X-Forwarded-For": "41.90.1.2"}).text
    with TestClient(app, client=("192.168.1.20", 50000)) as c:
        page = c.get("/console").text
        assert "window.VINITA_KEY = " not in page and "test-agent-key" not in page  # other machines still ask
