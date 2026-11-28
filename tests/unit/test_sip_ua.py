"""Vinita's SIP user agent against a fake Asterisk."""

import asyncio

import pytest

from voice_agent.telephony.sipmsg import SipMessage
from voice_agent.telephony.ua import CallFailed, SipConfig, SipUserAgent

from fake_pbx import FakePBX, in_dialog, incoming_invite

CFG = SipConfig(username="100101", password="secret", domain="api.techlup.co.ke", ws_url="wss://pbx/ws",
                display_name="Guru Nanak Hospital")  # fmt: skip


async def _ua(pbx: FakePBX, on_incoming=None):
    async def connect():
        return pbx

    seen = []

    async def default_incoming(call):
        seen.append(call)

    ua = SipUserAgent(CFG, on_incoming or default_incoming, connect=connect)
    task = asyncio.create_task(ua.run())
    await asyncio.wait_for(ua.registered.wait(), 2)
    return ua, task, seen


async def test_registers_with_digest_auth():
    pbx = FakePBX()
    ua, task, _ = await _ua(pbx)
    regs = pbx.sent_requests("REGISTER")
    assert len(regs) == 2 and regs[0].header("Authorization") is None
    auth = regs[1].header("Authorization")
    assert 'username="100101"' in auth and 'realm="asterisk"' in auth and "qop=auth" in auth and "secret" not in auth
    assert ua.status() == {"registered": True, "extension": "100101", "active_calls": 0, "last_error": None}
    task.cancel()


async def test_incoming_call_answer_and_remote_bye():
    pbx = FakePBX()
    ua, task, seen = await _ua(pbx)
    await pbx.push(incoming_invite())
    await pbx.until(lambda: seen)
    call = seen[0]
    assert call.remote_number == "0712000003" and "caller-offer" in call.offer_sdp
    assert [r.status for r in pbx.sent_responses()][:2] == [100, 180]
    await call.answer("v=0\r\nvinita-answer\r\n")
    ok = pbx.sent_responses(200)[-1]
    assert ok.method == "INVITE" and "vinita-answer" in ok.body and ok.tag("To") == call.local_tag
    await pbx.push(in_dialog("BYE"))
    await asyncio.wait_for(call.ended.wait(), 2)
    assert call.end_reason == "remote_hangup" and pbx.sent_responses(200)[-1].method == "BYE"
    task.cancel()


async def test_cancel_before_answer_and_options_keepalive():
    pbx = FakePBX()
    ua, task, seen = await _ua(pbx, on_incoming=lambda call: asyncio.sleep(0))
    await pbx.push(in_dialog("OPTIONS", call_id="opt", cseq=1))
    await pbx.until(lambda: any(r.method == "OPTIONS" and r.status == 200 for r in pbx.sent_responses()))
    await pbx.push(incoming_invite(call_id="c2"))
    await pbx.until(lambda: pbx.sent_responses(180))
    call = ua._calls["c2"]
    await pbx.push(in_dialog("CANCEL", call_id="c2", cseq=1))
    await asyncio.wait_for(call.ended.wait(), 2)
    assert call.end_reason == "caller_cancelled" and pbx.sent_responses(487)
    task.cancel()


async def test_outbound_call_with_invite_challenge_and_hangup():
    pbx = FakePBX()
    ua, task, _ = await _ua(pbx)
    call = await ua.invite("+254712000003")
    invites = pbx.sent_requests("INVITE")
    assert len(invites) == 2 and invites[0].request_uri == "sip:0712000003@api.techlup.co.ke"
    assert invites[1].header("Authorization") and invites[1].cseq == invites[0].cseq + 1 and not invites[0].body
    acks = pbx.sent_requests("ACK")
    assert acks and acks[0].header("To").endswith(
        "tag=callee"
    )  # ACK for the 401 carries its To tag (RFC 3261 17.1.1.3)
    assert acks[0].header("Via") == invites[0].header("Via")  # ...and the INVITE's branch
    assert "pbx-offer" in call.offer_sdp and call.remote_tag == "callee"
    await call.ack("v=0\r\nvinita-answer\r\n")
    ack = pbx.sent_requests("ACK")[-1]
    assert (
        "vinita-answer" in ack.body
        and ack.request_uri == "sip:pbx@10.0.0.1;transport=ws"
        and ack.cseq == invites[1].cseq
    )
    assert await call.refer("sip:2000@api.techlup.co.ke")
    assert pbx.sent_requests("REFER")[-1].header("Refer-To") == "<sip:2000@api.techlup.co.ke>"
    await call.hangup()
    assert pbx.sent_requests("BYE") and call.end_reason == "local_hangup"
    task.cancel()


async def test_outbound_busy_raises_and_acks():
    pbx = FakePBX(invite_responses=[(486, "Busy Here", "")])
    ua, task, _ = await _ua(pbx)
    with pytest.raises(CallFailed) as e:
        await ua.invite("+254712000003")
    assert e.value.status == 486 and pbx.sent_requests("ACK") and not ua._calls
    task.cancel()


def test_dial_formats():
    for fmt, expected in (("{local}", "0712000003"), ("{msisdn}", "254712000003"), ("{number}", "+254712000003")):
        ua = SipUserAgent(SipConfig(**{**CFG.__dict__, "dial_format": fmt}), on_incoming=None)
        assert ua.dial_target("+254712000003") == f"sip:{expected}@api.techlup.co.ke"


def test_message_roundtrip_keeps_body_length():
    m = SipMessage("BYE sip:x SIP/2.0", [("Call-ID", "a"), ("CSeq", "2 BYE")], "")
    assert SipMessage.parse(m.serialize()).header("Content-Length") == "0"
