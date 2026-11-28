"""Vinita's SIP phone: a SIP-over-WebSocket user agent (RFC 7118) for the hospital's Asterisk PBX.

It keeps extension SIP_USERNAME registered, answers incoming calls and places outgoing ones.
Media is WebRTC (DTLS-SRTP + ICE) and is handled by the caller of this module (see
``telephony/media.py``): this class only moves SDP offers and answers.

Outgoing calls use a *late offer*: the INVITE carries no SDP, Asterisk puts its offer in the
200 OK, and our answer travels in the ACK. That keeps a single "answer an offer" media path for
both directions.
"""

import asyncio
import contextlib
import secrets
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import websockets
from loguru import logger

from voice_agent.telephony.sipmsg import (
    SipMessage,
    digest_authorization,
    new_branch,
    new_call_id,
    new_tag,
    parse_challenge,
    response_to,
    uri_user,
)

USER_AGENT = "GuruNanak-Vinita/0.1"
ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS, INFO, NOTIFY, REFER"
RECONNECT_DELAYS = (1, 2, 5, 10, 30)


@dataclass
class SipConfig:
    username: str
    password: str
    domain: str
    ws_url: str
    display_name: str = "Guru Nanak Hospital"
    register_expires: int = 300
    dial_format: str = "{local}"  # how a Kenyan number becomes the INVITE user part, see dial_target()


class CallFailed(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(f"{status} {reason}")
        self.status, self.reason = status, reason


@dataclass
class SipCall:
    ua: "SipUserAgent"
    call_id: str
    direction: str  # "inbound" | "outbound"
    remote_number: str | None
    local_tag: str
    remote_tag: str | None = None
    remote_target: str | None = None  # Contact of the other side: Request-URI for in-dialog requests
    route_set: list[str] = field(default_factory=list)
    local_uri: str = ""
    remote_uri: str = ""  # the remote From/To value without tag
    offer_sdp: str = ""
    local_sdp: str = ""
    invite: SipMessage | None = None  # inbound only
    answered: bool = False
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    end_reason: str | None = None
    local_cseq: int = 1

    async def answer(self, sdp: str) -> None:
        """Inbound: accept the call with our SDP answer (200 OK)."""
        assert self.direction == "inbound" and self.invite is not None
        self.local_sdp, self.answered = sdp, True
        await self.ua._send(
            response_to(
                self.invite,
                200,
                "OK",
                to_tag=self.local_tag,
                body=sdp,
                extra=[
                    ("Contact", self.ua.contact),
                    ("Allow", ALLOW),
                    ("Content-Type", "application/sdp"),
                    ("User-Agent", USER_AGENT),
                ],
            )
        )

    async def reject(self, status: int = 486, reason: str = "Busy Here") -> None:
        assert self.direction == "inbound" and self.invite is not None
        await self.ua._send(response_to(self.invite, status, reason, to_tag=self.local_tag))
        self._finish(f"rejected_{status}")

    async def ack(self, sdp: str) -> None:
        """Outbound: confirm the 200 OK, carrying our SDP answer to Asterisk's offer."""
        self.local_sdp, self.answered = sdp, True
        await self.ua._send(self._in_dialog("ACK", cseq=self.local_cseq, body=sdp, content_type="application/sdp"))

    async def refer(self, target_uri: str) -> bool:
        """Blind-transfer the answered call to ``target_uri`` (RFC 3515). Asterisk then sends BYE."""
        if not self.answered or self.ended.is_set():
            return False
        self.local_cseq += 1
        msg = self._in_dialog("REFER", cseq=self.local_cseq)
        msg.headers += [
            ("Refer-To", f"<{target_uri}>"),
            ("Referred-By", f"<{self.ua.aor}>"),
            ("Contact", self.ua.contact),
        ]
        try:
            resp = await self.ua._request(msg, wait_secs=10)
        except Exception as exc:
            logger.warning(f"sip {self.call_id}: REFER failed: {exc!r}")
            return False
        ok = resp.status in (200, 202)
        logger.info(f"sip {self.call_id}: transfer to {target_uri} -> {resp.status} {resp.reason}")
        return ok

    async def hangup(self) -> None:
        if self.ended.is_set():
            return
        if self.answered:
            self.local_cseq += 1
            try:
                await self.ua._request(self._in_dialog("BYE", cseq=self.local_cseq), wait_secs=5)
            except Exception as exc:  # the other side may already be gone
                logger.warning(f"sip {self.call_id}: BYE failed: {exc!r}")
        elif self.direction == "inbound" and self.invite is not None:
            await self.reject(480, "Temporarily Unavailable")
        self._finish("local_hangup")

    def _in_dialog(self, method: str, *, cseq: int, body: str = "", content_type: str | None = None) -> SipMessage:
        msg = SipMessage(
            f"{method} {self.remote_target} SIP/2.0",
            [
                ("Via", self.ua.via()),
                ("Max-Forwards", "70"),
                ("From", f"{self.local_uri};tag={self.local_tag}"),
                ("To", f"{self.remote_uri};tag={self.remote_tag}" if self.remote_tag else self.remote_uri),
                ("Call-ID", self.call_id),
                ("CSeq", f"{cseq} {method}"),
                ("User-Agent", USER_AGENT),
            ],
            body,
        )
        msg.headers += [("Route", r) for r in self.route_set]
        if content_type:
            msg.headers.append(("Content-Type", content_type))
        return msg

    def _finish(self, reason: str) -> None:
        if not self.ended.is_set():
            self.end_reason = reason
            self.ended.set()
            self.ua._calls.pop(self.call_id, None)


def _strip_tag(value: str) -> str:
    return value.split(";tag=")[0].strip()


def _contact_uri(value: str | None) -> str | None:
    if not value:
        return None
    if "<" in value:
        return value[value.index("<") + 1 : value.index(">")]
    return value.split(";")[0].strip()


class SipUserAgent:
    def __init__(
        self, cfg: SipConfig, on_incoming: Callable[[SipCall], Awaitable[None]], *, connect: Callable | None = None
    ):
        self.cfg = cfg
        self._on_incoming = on_incoming
        self._connect = connect or self._default_connect
        self._ws = None
        self._host = f"{secrets.token_hex(4)}.invalid"  # RFC 7118 §5.2: WS clients use a fake host
        self._calls: dict[str, SipCall] = {}
        self._pending: dict[tuple[str, int, str], asyncio.Future] = {}
        self._provisional: dict[tuple[str, int, str], Callable[[SipMessage], None]] = {}
        self._reg_call_id, self._reg_tag, self._reg_cseq = new_call_id(), new_tag(), 0
        self.registered = asyncio.Event()
        self.last_error: str | None = None
        self._stopping = False
        self._tasks: set[asyncio.Task] = set()

    # --- identity -----------------------------------------------------
    @property
    def aor(self) -> str:
        return f"sip:{self.cfg.username}@{self.cfg.domain}"

    @property
    def contact(self) -> str:
        return f"<sip:{self.cfg.username}@{self._host};transport=ws>"

    def via(self) -> str:
        return f"SIP/2.0/WSS {self._host};branch={new_branch()};rport"

    def dial_target(self, number: str) -> str:
        """E.164 '+254712345678' -> Request-URI per SIP_DIAL_FORMAT ({number}, {local}, {msisdn})."""
        digits = number.lstrip("+")
        local = "0" + digits[3:] if digits.startswith("254") else digits
        user = self.cfg.dial_format.format(number=number, local=local, msisdn=digits)
        return f"sip:{user}@{self.cfg.domain}"

    def status(self) -> dict:
        return {
            "registered": self.registered.is_set(),
            "extension": self.cfg.username,
            "active_calls": len(self._calls),
            "last_error": self.last_error,
        }

    # --- lifecycle ----------------------------------------------------
    async def _default_connect(self):
        return await websockets.connect(
            self.cfg.ws_url,
            subprotocols=["sip"],
            ssl=ssl.create_default_context(),
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
        )

    async def run(self) -> None:
        """Connect, register and serve forever, reconnecting with backoff."""
        attempt = 0
        while not self._stopping:
            try:
                self._ws = await self._connect()
                reader = asyncio.create_task(self._read_loop())
                reader.add_done_callback(lambda t: t.cancelled() or t.exception())  # consumed below
                await self._register()
                attempt = 0
                refresher = asyncio.create_task(self._refresh_loop())
                done, _ = await asyncio.wait({reader, refresher}, return_when=asyncio.FIRST_COMPLETED)
                for t in (reader, refresher):
                    t.cancel()
                for t in done:
                    if not t.cancelled() and t.exception():
                        raise t.exception()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(f"sip: connection problem ({self.last_error})")
            finally:
                self.registered.clear()
                self._fail_pending("transport closed")
            if self._stopping:
                break
            delay = RECONNECT_DELAYS[min(attempt, len(RECONNECT_DELAYS) - 1)]
            attempt += 1
            await asyncio.sleep(delay)

    async def stop(self) -> None:
        self._stopping = True
        for call in list(self._calls.values()):
            await call.hangup()
        if self.registered.is_set():
            with contextlib.suppress(Exception):
                await self._register(expires=0)
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()

    # --- transport ----------------------------------------------------
    async def _send(self, msg: SipMessage) -> None:
        if self._ws is None:
            raise ConnectionError("not connected")
        await self._ws.send(msg.serialize())

    async def _request(self, msg: SipMessage, *, wait_secs: float = 32, on_provisional=None) -> SipMessage:
        key = (msg.call_id, msg.cseq, msg.method)
        fut = asyncio.get_running_loop().create_future()
        self._pending[key] = fut
        if on_provisional:
            self._provisional[key] = on_provisional
        try:
            await self._send(msg)
            return await asyncio.wait_for(fut, wait_secs)
        finally:
            self._pending.pop(key, None)
            self._provisional.pop(key, None)

    def _fail_pending(self, why: str) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError(why))
        self._pending.clear()

    async def _read_loop(self) -> None:
        async for raw in self._ws:
            if isinstance(raw, bytes):
                raw = raw.decode(errors="replace")
            if not raw.strip():  # CRLF keepalive
                continue
            try:
                msg = SipMessage.parse(raw)
            except Exception:
                logger.warning("sip: unparseable message dropped")
                continue
            if msg.is_response:
                self._on_response(msg)
            else:
                task = asyncio.create_task(self._on_request(msg))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        raise ConnectionError("websocket closed")

    def _on_response(self, msg: SipMessage) -> None:
        key = (msg.call_id, msg.cseq, msg.method)
        if msg.status < 200:
            if cb := self._provisional.get(key):
                cb(msg)
            return
        fut = self._pending.get(key)
        if fut and not fut.done():
            fut.set_result(msg)
        elif msg.method == "INVITE" and msg.status == 200 and (call := self._calls.get(msg.call_id)) and call.local_sdp:
            # retransmitted 200 OK: our ACK was lost, send it again
            task = asyncio.create_task(call.ack(call.local_sdp))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    # --- registration -------------------------------------------------
    def _register_msg(self, expires: int, auth: str | None = None) -> SipMessage:
        self._reg_cseq += 1
        msg = SipMessage(
            f"REGISTER sip:{self.cfg.domain} SIP/2.0",
            [
                ("Via", self.via()),
                ("Max-Forwards", "70"),
                ("From", f'"{self.cfg.display_name}" <{self.aor}>;tag={self._reg_tag}'),
                ("To", f"<{self.aor}>"),
                ("Call-ID", self._reg_call_id),
                ("CSeq", f"{self._reg_cseq} REGISTER"),
                ("Contact", f"{self.contact};expires={expires}"),
                ("Expires", str(expires)),
                ("Allow", ALLOW),
                ("User-Agent", USER_AGENT),
            ],
        )
        if auth:
            msg.headers.append(("Authorization", auth))
        return msg

    async def _register(self, expires: int | None = None) -> None:
        expires = self.cfg.register_expires if expires is None else expires
        resp = await self._request(self._register_msg(expires), wait_secs=10)
        if resp.status in (401, 407):
            hdr = "WWW-Authenticate" if resp.status == 401 else "Proxy-Authenticate"
            auth = digest_authorization(
                challenge=parse_challenge(resp.header(hdr, "")),
                method="REGISTER",
                uri=f"sip:{self.cfg.domain}",
                username=self.cfg.username,
                password=self.cfg.password,
            )
            resp = await self._request(self._register_msg(expires, auth), wait_secs=10)
        if resp.status != 200:
            self.registered.clear()
            raise CallFailed(resp.status, f"registration refused: {resp.reason}")
        if expires:
            self._granted = int(resp.header("Expires") or expires)
            self.registered.set()
            self.last_error = None
            logger.info(f"sip: registered {self.aor} for {self._granted}s")
        else:
            self.registered.clear()

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(max(30, int(getattr(self, "_granted", self.cfg.register_expires) * 0.8)))
            await self._register()

    # --- incoming requests --------------------------------------------
    async def _on_request(self, req: SipMessage) -> None:
        m = req.method
        call = self._calls.get(req.call_id)
        if m == "OPTIONS":
            await self._send(
                response_to(req, 200, "OK", to_tag=new_tag(), extra=[("Allow", ALLOW), ("Accept", "application/sdp")])
            )
        elif m == "INVITE" and call is None:
            await self._incoming_invite(req)
        elif m == "INVITE":  # re-INVITE (session refresh / hold): keep our current media
            await self._send(
                response_to(
                    req,
                    200,
                    "OK",
                    to_tag=call.local_tag,
                    body=call.local_sdp,
                    extra=[("Contact", self.contact), ("Content-Type", "application/sdp")],
                )
            )
        elif m == "ACK":
            pass
        elif m == "BYE":
            await self._send(response_to(req, 200, "OK"))
            if call:
                call._finish("remote_hangup")
        elif m == "CANCEL":
            await self._send(response_to(req, 200, "OK"))
            if call and not call.answered and call.invite is not None:
                await self._send(response_to(call.invite, 487, "Request Terminated", to_tag=call.local_tag))
                call._finish("caller_cancelled")
        elif m in ("INFO", "NOTIFY", "MESSAGE"):
            await self._send(response_to(req, 200, "OK"))
        else:
            await self._send(response_to(req, 405, "Method Not Allowed", extra=[("Allow", ALLOW)]))

    async def _incoming_invite(self, req: SipMessage) -> None:
        await self._send(response_to(req, 100, "Trying"))
        call = SipCall(
            ua=self,
            call_id=req.call_id,
            direction="inbound",
            remote_number=uri_user(req.header("From", "")),
            local_tag=new_tag(),
            remote_tag=req.tag("From"),
            remote_target=_contact_uri(req.header("Contact")),
            route_set=req.headers_named("Record-Route"),
            local_uri=_strip_tag(req.header("To", "")),
            remote_uri=_strip_tag(req.header("From", "")),
            offer_sdp=req.body,
            invite=req,
        )
        self._calls[call.call_id] = call
        await self._send(response_to(req, 180, "Ringing", to_tag=call.local_tag, extra=[("Contact", self.contact)]))
        logger.info(f"sip: incoming call {call.call_id} from {call.remote_number}")
        if not req.body.strip():
            await call.reject(488, "Not Acceptable Here")  # we only answer offers
            return
        try:
            await self._on_incoming(call)
        except Exception:
            logger.exception(f"sip {call.call_id}: incoming call handler failed")
            if not call.answered:
                await call.reject(500, "Server Internal Error")

    # --- outgoing calls -----------------------------------------------
    async def invite(
        self,
        number: str,
        *,
        ring_timeout: float = 45,
        on_ringing=None,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> SipCall:
        """Place a call. Returns once answered, with Asterisk's SDP offer in ``call.offer_sdp``;
        the caller must then ``await call.ack(answer_sdp)``. Raises CallFailed (486 busy, 480/408 no
        answer, 404, 603 declined, ...)."""
        await asyncio.wait_for(self.registered.wait(), 10)
        target = self.dial_target(number)
        call = SipCall(
            ua=self,
            call_id=new_call_id(),
            direction="outbound",
            remote_number=number,
            local_tag=new_tag(),
            remote_target=target,
            local_uri=f'"{self.cfg.display_name}" <{self.aor}>',
            remote_uri=f"<{target}>",
        )
        self._calls[call.call_id] = call

        def build(auth_hdr: tuple[str, str] | None) -> SipMessage:
            msg = SipMessage(
                f"INVITE {target} SIP/2.0",
                [
                    ("Via", self.via()),
                    ("Max-Forwards", "70"),
                    ("From", f"{call.local_uri};tag={call.local_tag}"),
                    ("To", call.remote_uri),
                    ("Call-ID", call.call_id),
                    ("CSeq", f"{call.local_cseq} INVITE"),
                    ("Contact", self.contact),
                    ("Allow", ALLOW),
                    ("Supported", "replaces, timer"),
                    ("User-Agent", USER_AGENT),
                ],
            )
            msg.headers += extra_headers or []
            if auth_hdr:
                msg.headers.append(auth_hdr)
            return msg

        try:
            msg = build(None)
            resp = await self._request(msg, wait_secs=ring_timeout, on_provisional=on_ringing)
            if resp.status in (401, 407):
                await self._ack_failure(msg, resp)
                hdr, out = (
                    ("WWW-Authenticate", "Authorization")
                    if resp.status == 401
                    else ("Proxy-Authenticate", "Proxy-Authorization")
                )
                call.local_cseq += 1
                auth = digest_authorization(
                    challenge=parse_challenge(resp.header(hdr, "")),
                    method="INVITE",
                    uri=target,
                    username=self.cfg.username,
                    password=self.cfg.password,
                )
                msg = build((out, auth))
                resp = await self._request(msg, wait_secs=ring_timeout, on_provisional=on_ringing)
        except TimeoutError:
            await self._cancel(msg)
            call._finish("no_answer")
            raise CallFailed(408, "No answer") from None
        except BaseException:
            call._finish("failed")
            raise

        if resp.status >= 300:
            await self._ack_failure(msg, resp)
            call._finish(f"failed_{resp.status}")
            raise CallFailed(resp.status, resp.reason)
        call.remote_tag = resp.tag("To")
        call.remote_target = _contact_uri(resp.header("Contact")) or target
        call.route_set = list(reversed(resp.headers_named("Record-Route")))
        call.offer_sdp = resp.body
        if not resp.body.strip():
            await call.ack("")
            await call.hangup()
            raise CallFailed(488, "Answer carried no SDP offer")
        return call

    async def _ack_failure(self, invite: SipMessage, resp: SipMessage) -> None:
        """ACK for a non-2xx final response: same branch and CSeq number as the INVITE (RFC 3261 §17.1.1.3)."""
        ack = SipMessage(
            f"ACK {invite.request_uri} SIP/2.0",
            [
                ("Via", invite.header("Via")),
                ("Max-Forwards", "70"),
                ("From", invite.header("From")),
                ("To", resp.header("To")),
                ("Call-ID", invite.call_id),
                ("CSeq", f"{invite.cseq} ACK"),
            ],
        )
        with contextlib.suppress(Exception):
            await self._send(ack)

    async def _cancel(self, invite: SipMessage) -> None:
        cancel = SipMessage(
            f"CANCEL {invite.request_uri} SIP/2.0",
            [
                ("Via", invite.header("Via")),
                ("Max-Forwards", "70"),
                ("From", invite.header("From")),
                ("To", invite.header("To")),
                ("Call-ID", invite.call_id),
                ("CSeq", f"{invite.cseq} CANCEL"),
            ],
        )
        with contextlib.suppress(Exception):
            await self._send(cancel)
