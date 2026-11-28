"""An in-memory stand-in for Asterisk's SIP-over-WebSocket endpoint, for UA tests."""

import asyncio

from voice_agent.telephony.sipmsg import SipMessage, response_to

CHALLENGE = 'Digest realm="asterisk",nonce="1795902311/abc",opaque="36d8",algorithm=MD5,qop="auth"'


class FakePBX:
    """Behaves like the WebSocket returned by websockets.connect(): async-iterable, .send(), .close()."""

    def __init__(self, *, invite_responses: list[tuple[int, str, str]] | None = None):
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.sent: list[SipMessage] = []
        self.invite_responses = invite_responses or [(401, "Unauthorized", ""), (200, "OK", "v=0\r\npbx-offer\r\n")]
        self.closed = False

    # websocket protocol -------------------------------------------------
    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self):
        self.closed = True
        await self.inbox.put(None)

    async def send(self, raw: str):
        msg = SipMessage.parse(raw)
        self.sent.append(msg)
        if msg.is_response:
            return
        if msg.method == "REGISTER":
            if msg.header("Authorization"):
                ok = response_to(msg, 200, "OK", to_tag="reg")
                ok.headers.append(("Expires", msg.header("Expires", "300")))
                await self.push(ok)
            else:
                await self.push(response_to(msg, 401, "Unauthorized", extra=[("WWW-Authenticate", CHALLENGE)]))
        elif msg.method == "INVITE":
            await self.push(response_to(msg, 100, "Trying"))
            status, reason, body = self.invite_responses.pop(0)
            extra = (
                [("WWW-Authenticate", CHALLENGE)] if status == 401 else [("Contact", "<sip:pbx@10.0.0.1;transport=ws>")]
            )
            await self.push(response_to(msg, status, reason, to_tag="callee", body=body, extra=extra))
        elif msg.method in ("BYE", "REFER"):
            await self.push(
                response_to(msg, 202 if msg.method == "REFER" else 200, "Accepted" if msg.method == "REFER" else "OK")
            )

    # helpers ------------------------------------------------------------
    async def push(self, msg: SipMessage | str):
        await self.inbox.put(msg if isinstance(msg, str) else msg.serialize())

    def sent_requests(self, method: str) -> list[SipMessage]:
        return [m for m in self.sent if not m.is_response and m.method == method]

    def sent_responses(self, status: int | None = None) -> list[SipMessage]:
        return [m for m in self.sent if m.is_response and (status is None or m.status == status)]

    async def until(self, predicate, wait_secs=2.0):
        async def wait():
            while not predicate():  # noqa: ASYNC110 - test helper polling a plain condition
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait(), wait_secs)


def incoming_invite(call_id="in-1", sdp="v=0\r\ncaller-offer\r\n", caller="0712000003") -> SipMessage:
    return SipMessage("INVITE sip:100101@x.invalid;transport=ws SIP/2.0", [
        ("Via", "SIP/2.0/WSS 10.0.0.1:8089;branch=z9hG4bKin1;rport"),
        ("From", f'"Caller" <sip:{caller}@api.techlup.co.ke>;tag=caller'),
        ("To", "<sip:100101@api.techlup.co.ke>"), ("Call-ID", call_id), ("CSeq", "1 INVITE"),
        ("Contact", f"<sip:{caller}@10.0.0.1:8089;transport=ws>"), ("Content-Type", "application/sdp"),
    ], sdp)  # fmt: skip


def in_dialog(method: str, call_id="in-1", cseq=2) -> SipMessage:
    return SipMessage(f"{method} sip:100101@x.invalid;transport=ws SIP/2.0", [
        ("Via", f"SIP/2.0/WSS 10.0.0.1:8089;branch=z9hG4bK{method.lower()}{cseq};rport"),
        ("From", '"Caller" <sip:0712000003@api.techlup.co.ke>;tag=caller'),
        ("To", "<sip:100101@api.techlup.co.ke>"), ("Call-ID", call_id), ("CSeq", f"{cseq} {method}"),
    ])  # fmt: skip
