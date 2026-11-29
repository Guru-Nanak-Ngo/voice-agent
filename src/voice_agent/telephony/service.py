"""CallManager: joins Vinita's SIP phone, WebRTC media, call sessions and the conversation pipeline."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from loguru import logger

from voice_agent.config import Settings
from voice_agent.flows.context import CallContext
from voice_agent.sessions.models import CallRequest, CallSession, Direction, Outcome, Purpose
from voice_agent.sessions.store import CapacityError, SessionStore
from voice_agent.telephony.media import SIP_SAMPLE_RATE, answer_offer, build_transport
from voice_agent.telephony.phone import normalize_ke_mobile
from voice_agent.telephony.ua import CallFailed, SipCall, SipConfig, SipUserAgent

CallRunner = Callable[..., Awaitable[None]]  # run_call(transport, ctx, settings, sample_rate=...)
Finish = Callable[[CallSession, Outcome], Awaitable[None]]

_FAILURE_OUTCOMES = {
    486: Outcome.BUSY,
    600: Outcome.BUSY,
    603: Outcome.DECLINED,
    408: Outcome.NO_ANSWER,
    480: Outcome.NO_ANSWER,
    487: Outcome.NO_ANSWER,
}


class NotRegistered(Exception):
    pass


class NumberBusy(Exception):
    """Vinita is already on a call with this number (live test 2026-11-29: two survey calls to one phone)."""

    def __init__(self, session: CallSession):
        self.session = session


class BrowserCall:
    """A console test call from a browser microphone: same shape as SipCall, no phone line behind it."""

    def __init__(self, session_id: str):
        self.call_id = f"browser-{session_id}"
        self.ended = asyncio.Event()
        self.answered = True

    async def hangup(self) -> None:
        self.ended.set()

    async def refer(self, target_uri: str) -> bool:
        logger.info(f"{self.call_id}: transfer to {target_uri} skipped (browser test call has no phone line)")
        return False


class CallManager:
    def __init__(
        self,
        *,
        settings: Settings,
        store: SessionStore,
        events,
        backend_for,
        finish: Finish,
        call_runner: CallRunner,
        answer=answer_offer,
        transport_factory=build_transport,
        ua: SipUserAgent | None = None,
        console=None,
    ):
        self.settings, self.store, self.events = settings, store, events
        self._backend_for, self._finish, self._run = backend_for, finish, call_runner
        self._answer, self._transport_factory = answer, transport_factory
        self.ua = ua
        self.console = console  # ConsoleBus or None
        self._ua_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._calls: dict[str, SipCall] = {}  # session id -> SIP call
        self.transfer_targets = {
            k: v
            for k, v in (
                ("reception", settings.sip_transfer_reception),
                ("emergency_desk", settings.sip_transfer_emergency or settings.sip_transfer_reception),
                ("nurse", settings.sip_transfer_nurse or settings.sip_transfer_reception),
            )
            if v
        }

    # --- lifecycle ----------------------------------------------------
    async def start(self) -> None:
        if self.ua is None and self.settings.sip_enabled:
            cfg = SipConfig(
                username=self.settings.sip_username,
                password=self.settings.sip_password.get_secret_value(),
                domain=self.settings.sip_domain,
                ws_url=self.settings.sip_ws_url,
                display_name=self.settings.sip_display_name,
                dial_format=self.settings.sip_dial_format,
            )
            self.ua = SipUserAgent(cfg, self._on_incoming)
        if self.ua is not None:
            self._ua_task = asyncio.create_task(self.ua.run())

    async def stop(self) -> None:
        if self.ua is not None:
            await self.ua.stop()
        for t in [self._ua_task, *self._tasks]:
            if t:
                t.cancel()

    def status(self) -> dict:
        return self.ua.status() if self.ua else {"registered": False, "enabled": False}

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    # --- outbound -----------------------------------------------------
    def place_call(self, request: CallRequest) -> CallSession:
        """Create the session and start dialling in the background. Raises CapacityError / NotRegistered."""
        if self.ua is None or not self.ua.registered.is_set():
            raise NotRegistered
        if existing := self.store.live_with_phone(request.patient_phone):
            raise NumberBusy(existing)
        session = self.store.create(request)
        self._publish_created(session)
        self._spawn(self._dial(session))
        return session

    async def _dial(self, session: CallSession) -> None:
        try:
            call = await self.ua.invite(session.request.patient_phone)
        except CallFailed as exc:
            logger.info(f"{session.id}: outbound call failed {exc.status} {exc.reason}")
            await self._finish(session, _FAILURE_OUTCOMES.get(exc.status, Outcome.FAILED))
            return
        except Exception:
            logger.exception(f"{session.id}: outbound call error")
            await self._finish(session, Outcome.FAILED)
            return
        try:
            conn, answer = await self._answer(call.offer_sdp, stun_url=self.settings.sip_stun_url)
        except Exception:
            logger.exception(f"{session.id}: could not answer the media offer")
            await call.ack("")
            await call.hangup()
            await self._finish(session, Outcome.FAILED)
            return
        await call.ack(answer)
        await self._converse(session, call, conn)

    # --- inbound ------------------------------------------------------
    async def _on_incoming(self, call: SipCall) -> None:
        phone = normalize_ke_mobile(call.remote_number)
        try:
            session = self.store.create(
                CallRequest(
                    purpose=Purpose.BOOKING,
                    direction=Direction.INBOUND,
                    patient_phone=phone,
                    caller_id=call.remote_number,
                )
            )
        except CapacityError:
            await call.reject(486, "Busy Here")
            return
        self._publish_created(session)
        try:
            conn, answer = await self._answer(call.offer_sdp, stun_url=self.settings.sip_stun_url)
        except Exception:
            logger.exception(f"{session.id}: could not answer the media offer")
            await call.reject(488, "Not Acceptable Here")
            await self._finish(session, Outcome.FAILED)
            return
        await call.answer(answer)
        self._spawn(self._converse(session, call, conn))

    # --- browser test calls (developer console) ------------------------
    async def start_browser_call(self, request: CallRequest, offer_sdp: str) -> tuple[CallSession, str]:
        """Talk to Vinita from a browser microphone (console). Returns (session, answer_sdp)."""
        session = self.store.create(request)
        self._publish_created(session, channel="browser")
        try:
            conn, answer = await self._answer(offer_sdp, stun_url=self.settings.sip_stun_url)
        except Exception:
            await self._finish(session, Outcome.FAILED)
            raise
        self._spawn(self._converse(session, BrowserCall(session.id), conn))
        return session, answer

    def _publish_created(self, session: CallSession, channel: str = "phone") -> None:
        if self.console:
            r = session.request
            self.console.publish(
                session.id,
                "call.created",
                channel=channel,
                direction=r.direction.value,
                purpose=r.purpose.value,
                patient_phone=r.patient_phone,
                caller_id=r.caller_id,
                language=r.language.value if r.language else None,
                reference=r.reference,
            )

    # --- the conversation ---------------------------------------------
    async def _converse(self, session: CallSession, call, conn) -> None:
        """Run the conversation on an answered call (SipCall or BrowserCall)."""
        self.store.activate(session)
        self._calls[session.id] = call
        if self.console:
            self.console.publish(session.id, "call.active")
        ctx = CallContext(
            session=session,
            backend=self._backend_for(session.id),
            events=self.events,
            agent_name=self.settings.agent_name,
            email_enabled=self.settings.booking_email_enabled
            and bool(self.settings.pingram_api_key.get_secret_value()),
            transfer_targets=self.transfer_targets,
            console=self.console,
        )
        self.events.notify(
            "session.started",
            session,
            {
                "purpose": session.request.purpose.value,
                "direction": session.request.direction.value,
                "caller_id": session.request.caller_id,
                "patient_phone": session.request.patient_phone,
                "language": session.language.value if session.language else None,
            },
        )
        outcome = Outcome.FAILED
        conversation = asyncio.create_task(
            self._run(self._transport_factory(conn), ctx, self.settings, sample_rate=SIP_SAMPLE_RATE)
        )
        remote_gone = asyncio.create_task(call.ended.wait())
        try:
            done, _ = await asyncio.wait({conversation, remote_gone}, return_when=asyncio.FIRST_COMPLETED)
            if remote_gone in done:  # caller hung up (BYE); media may not notice for seconds
                conversation.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await conversation
                outcome = ctx.outcome or Outcome.CALLER_HUNG_UP
            else:
                if exc := conversation.exception():
                    logger.opt(exception=exc).error(f"{session.id}: conversation crashed")
                outcome = ctx.outcome or Outcome.NO_ACTION
                if ctx.pending_transfer and (ext := self.transfer_targets.get(ctx.pending_transfer)):
                    if not await call.refer(f"sip:{ext}@{self.settings.sip_domain}"):
                        outcome = ctx.outcome = Outcome.FAILED if outcome is Outcome.TRANSFERRED else outcome
                        await call.hangup()
                else:
                    await call.hangup()
        finally:
            remote_gone.cancel()
            self._calls.pop(session.id, None)
            with contextlib.suppress(Exception):
                await conn.disconnect()
            await self._finish(session, outcome)

    async def hangup(self, session: CallSession) -> bool:
        call = self._calls.get(session.id)
        if call is None:
            return False
        session.hangup_requested.set()  # run_call says goodbye, then the pipeline ends and we send BYE
        return True
