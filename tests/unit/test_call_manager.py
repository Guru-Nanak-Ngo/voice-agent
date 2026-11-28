"""CallManager: SIP calls -> sessions -> conversation, with a fake PBX, fake media and a fake conversation."""

import asyncio

from voice_agent.backend.mock import DEMO_SURVEY_APPOINTMENT_ID, MockBackend
from voice_agent.config import Settings
from voice_agent.sessions.models import CallRequest, Outcome, SessionStatus
from voice_agent.sessions.store import SessionStore
from voice_agent.telephony.service import CallManager
from voice_agent.telephony.ua import SipConfig, SipUserAgent

from conftest import RecordingEvents
from fake_pbx import FakePBX, in_dialog, incoming_invite


class FakeConn:
    disconnected = False

    async def disconnect(self):
        self.disconnected = True


async def fake_answer(offer, *, stun_url):
    assert offer.strip()
    return FakeConn(), "v=0\r\nvinita-answer\r\n"


def _manager(pbx, runner, **settings_kw):
    settings = Settings(agent_api_key="k", voice_webhook_secret="w", _env_file=None, sip_domain="api.techlup.co.ke",
                        **settings_kw)  # fmt: skip
    store = SessionStore(connect_timeout_secs=60, retention_secs=60, max_concurrent=5)
    events = RecordingEvents()
    finished = []

    async def finish(session, outcome):
        if store.end(session, outcome):
            finished.append((session, outcome))

    async def connect():
        return pbx

    mgr = CallManager(settings=settings, store=store, events=events, backend_for=lambda _: MockBackend(),
                      finish=finish, call_runner=runner, answer=fake_answer, transport_factory=lambda conn: "transport",
                      ua=None)  # fmt: skip
    mgr.ua = SipUserAgent(SipConfig(username="100101", password="p", domain="api.techlup.co.ke", ws_url="wss://x"),
                          mgr._on_incoming, connect=connect)  # fmt: skip
    return mgr, store, events, finished


async def test_inbound_call_runs_booking_conversation_then_hangs_up():
    seen = {}

    async def runner(transport, ctx, settings, *, sample_rate):
        seen.update(transport=transport, purpose=ctx.session.request.purpose, phone=ctx.session.request.patient_phone,
                    rate=sample_rate)  # fmt: skip
        ctx.outcome = Outcome.COMPLETED

    pbx = FakePBX()
    mgr, store, events, finished = _manager(pbx, runner)
    await mgr.start()
    await asyncio.wait_for(mgr.ua.registered.wait(), 2)
    await pbx.push(incoming_invite(caller="0712000003"))
    await pbx.until(lambda: finished)
    session, outcome = finished[0]
    assert outcome is Outcome.COMPLETED and session.status is SessionStatus.ENDED
    assert seen == {"transport": "transport", "purpose": "booking", "phone": "+254712000003", "rate": 16000}
    assert "vinita-answer" in pbx.sent_responses(200)[0].body and pbx.sent_requests("BYE")
    assert events.events() == ["session.started"]  # session.ended is sent by the app's finish()
    await mgr.stop()


async def test_remote_hangup_cancels_conversation():
    started = asyncio.Event()

    async def runner(transport, ctx, settings, *, sample_rate):
        started.set()
        await asyncio.sleep(30)

    pbx = FakePBX()
    mgr, store, events, finished = _manager(pbx, runner)
    await mgr.start()
    await asyncio.wait_for(mgr.ua.registered.wait(), 2)
    await pbx.push(incoming_invite())
    await asyncio.wait_for(started.wait(), 2)
    await pbx.push(in_dialog("BYE"))
    await pbx.until(lambda: finished)
    assert finished[0][1] is Outcome.CALLER_HUNG_UP and not pbx.sent_requests("BYE")
    await mgr.stop()


async def test_transfer_happens_after_vinita_finishes_speaking():
    async def runner(transport, ctx, settings, *, sample_rate):
        from voice_agent.flows.common import request_transfer

        assert await request_transfer(ctx, "emergency", "chest pain", target="emergency_desk")

    pbx = FakePBX()
    mgr, store, events, finished = _manager(pbx, runner, sip_transfer_reception="2000", sip_transfer_emergency="2999")
    await mgr.start()
    await asyncio.wait_for(mgr.ua.registered.wait(), 2)
    await pbx.push(incoming_invite())
    await pbx.until(lambda: finished)
    assert finished[0][1] is Outcome.TRANSFERRED
    assert pbx.sent_requests("REFER")[0].header("Refer-To") == "<sip:2999@api.techlup.co.ke>"
    assert not pbx.sent_requests("BYE")  # Asterisk ends our leg after the transfer
    assert ("transfer.requested", {"target": "emergency_desk", "reason": "emergency", "note": "chest pain",
                                   "extension": "2999"}) in events.sent  # fmt: skip
    await mgr.stop()


async def test_outbound_survey_call_and_busy():
    ran = []

    async def runner(transport, ctx, settings, *, sample_rate):
        ran.append(ctx.session.request.purpose)
        ctx.outcome = Outcome.COMPLETED

    pbx = FakePBX(invite_responses=[(200, "OK", "v=0\r\npbx-offer\r\n"), (486, "Busy Here", "")])
    mgr, store, events, finished = _manager(pbx, runner)
    await mgr.start()
    await asyncio.wait_for(mgr.ua.registered.wait(), 2)
    req = CallRequest(purpose="survey", patient_phone="+254712000003", appointment_id=DEMO_SURVEY_APPOINTMENT_ID)
    s1 = mgr.place_call(req)
    await pbx.until(lambda: len(finished) == 1)
    assert finished[0] == (s1, Outcome.COMPLETED) and ran == ["survey"]
    assert "vinita-answer" in pbx.sent_requests("ACK")[-1].body
    s2 = mgr.place_call(req)
    await pbx.until(lambda: len(finished) == 2)
    assert finished[1] == (s2, Outcome.BUSY)
    await mgr.stop()
