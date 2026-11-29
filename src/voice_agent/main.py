"""FastAPI app factory and entrypoint (`voice-agent` / `python -m voice_agent.main`)."""

import asyncio
import contextlib
import sys
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from loguru import logger

from voice_agent.api import envelope
from voice_agent.api.routes import router
from voice_agent.backend import HttpBackend, MockBackend
from voice_agent.config import Settings, get_settings
from voice_agent.console.bus import ConsoleBus
from voice_agent.console.routes import router as console_router
from voice_agent.events.webhooks import WebhookSender
from voice_agent.followups.pingram import PingramClient
from voice_agent.followups.service import FollowUpService
from voice_agent.sessions.models import CallSession, Outcome
from voice_agent.sessions.store import SessionStore
from voice_agent.telephony.service import CallManager

SWEEP_INTERVAL_SECS = 5


def _default_call_runner():
    from voice_agent.pipeline.bot import run_call  # imported lazily: heavy (VAD model, speech services)

    return run_call


def create_app(
    settings: Settings | None = None,
    *,
    call_runner: Callable[..., Awaitable[None]] | None = None,
    http_client: httpx.AsyncClient | None = None,
    webhook_retry_delays=(1, 5, 25),
    sip_ua=None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = http_client or httpx.AsyncClient()
        mock = MockBackend() if settings.backend_mode == "mock" else None
        app.state.events = WebhookSender(
            settings.webhook_url,
            settings.voice_webhook_secret.get_secret_value(),
            client,
            retry_delays=webhook_retry_delays,
        )
        app.state.backend_for = (
            (lambda _sid: mock)
            if mock
            else (
                lambda sid: HttpBackend(
                    client,
                    base_url=settings.backend_url,
                    token=settings.backend_token.get_secret_value(),
                    request_id=sid,
                )
            )
        )

        async def finish(session: CallSession, outcome: Outcome) -> None:
            if not app.state.store.end(session, outcome):
                return
            data = {
                "outcome": outcome.value,
                "duration_secs": int((session.ended_at - session.connected_at).total_seconds())
                if session.connected_at and session.ended_at
                else 0,
                "language": session.language.value if session.language else None,
                "patient_id": session.patient_id,
                "appointment_ids": session.appointment_ids,
                "feedback_id": session.feedback_id,
                "summary": session.summary,
                "survey": session.survey,
            }
            if settings.send_transcripts:
                data["transcript"] = [
                    {"role": t.role, "text": t.text, "at": t.at.isoformat()} for t in session.transcript
                ]
            app.state.events.notify("session.ended", session, data)
            app.state.console.publish(
                session.id,
                "call.ended",
                outcome=outcome.value,
                summary=session.summary,
                duration_secs=data["duration_secs"],
                appointment_ids=session.appointment_ids,
                feedback_id=session.feedback_id,
            )
            if app.state.followups.enabled and (session.appointment_ids or session.survey):
                task = asyncio.create_task(  # background: never delays the hang-up
                    app.state.followups.after_call(
                        session,
                        app.state.backend_for(session.id),
                        agent=settings.agent_name,
                        booking=settings.booking_email_enabled,
                        survey=settings.survey_email_enabled,
                    )
                )
                background.add(task)
                task.add_done_callback(background.discard)

        background: set[asyncio.Task] = set()
        app.state.finish = finish
        key = settings.pingram_api_key.get_secret_value()
        app.state.followups = FollowUpService(
            PingramClient(client, api_key=key, base_url=settings.pingram_base_url) if key else None,
            notification_type=settings.pingram_notification_type,
            hospital=settings.hospital_name,
            hospital_phone=settings.hospital_phone,
            email_from_name=settings.pingram_email_from_name,
            email_from_address=settings.pingram_email_from_address,
            email_reply_to=settings.pingram_email_reply_to,
            sms_from=settings.pingram_sms_from,
            sms_enabled=settings.followup_sms_enabled,
            on_email=lambda e: app.state.console.publish(None, "email", **e),
        )
        app.state.calls = CallManager(
            settings=settings,
            store=app.state.store,
            events=app.state.events,
            backend_for=app.state.backend_for,
            finish=finish,
            call_runner=app.state.call_runner,
            ua=sip_ua,
            console=app.state.console,
        )
        await app.state.calls.start()

        async def sweeper():
            while True:
                await asyncio.sleep(SWEEP_INTERVAL_SECS)
                for s in app.state.store.sweep():
                    # store.sweep already marked them ended; send the webhook directly
                    app.state.events.notify(
                        "session.ended", s, {"outcome": Outcome.NOT_CONNECTED.value, "duration_secs": 0}
                    )

        task = asyncio.create_task(sweeper())
        sip_state = "on" if settings.sip_enabled or sip_ua else "off"
        logger.info(
            f"voice agent up: backend_mode={settings.backend_mode}, sip={sip_state}, "
            f"followups={'on' if app.state.followups.enabled else 'off'}"
        )
        try:
            yield
        finally:
            await app.state.calls.stop()
            await app.state.events.drain()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if http_client is None:
                await client.aclose()

    app = FastAPI(
        title=settings.app_name, version="v1", lifespan=lifespan, docs_url="/v1/docs", openapi_url="/v1/openapi.json"
    )
    app.state.settings = settings
    app.state.console = ConsoleBus(enabled=settings.console_enabled)
    app.state.store = SessionStore(
        connect_timeout_secs=settings.session_connect_timeout_secs,
        retention_secs=settings.session_retention_secs,
        max_concurrent=settings.max_concurrent_sessions,
    )
    app.state.call_runner = call_runner or _default_call_runner()
    envelope.install(app)
    app.include_router(router)
    app.include_router(console_router)
    return app


def run() -> None:
    import uvicorn

    settings = get_settings()
    logger.remove()
    logger.add(sys.stderr, level=settings.log_level)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    run()
