"""Developer console: GET /console, WS /v1/console/stream (live events), POST /v1/console/webrtc (browser call)."""

import asyncio
import contextlib
import hmac
import json
from pathlib import Path

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from voice_agent.api.envelope import ApiError, ok
from voice_agent.api.routes import Auth
from voice_agent.backend.client import BackendError
from voice_agent.backend.mock import DEMO_PATIENT_PHONE, DEMO_SURVEY_APPOINTMENT_ID
from voice_agent.sessions.models import ULID_PATTERN, CallRequest, Direction, Language, Purpose
from voice_agent.sessions.store import CapacityError
from voice_agent.telephony.phone import normalize_ke_mobile

PAGE = Path(__file__).with_name("index.html")
router = APIRouter()


def _enabled(request_or_ws) -> bool:
    return request_or_ws.app.state.settings.console_enabled


@router.get("/console", include_in_schema=False)
async def console_page(request: Request):
    if not _enabled(request):
        raise ApiError(404, "The console is disabled. Set CONSOLE_ENABLED=true to use it.")
    html = PAGE.read_text(encoding="utf-8")
    # Opened on this machine: sign the page in with AGENT_API_KEY from .env, so there's no key prompt.
    # Opened from anywhere else, the page still asks for the key.
    if _is_local(request):
        key = request.app.state.settings.agent_api_key.get_secret_value()
        html = html.replace("/*__CONSOLE_KEY__*/", f"window.VINITA_KEY = {json.dumps(key)};", 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _is_local(request: Request) -> bool:
    """A browser on this machine, not proxied (a forwarded request is treated as remote)."""
    host = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for") or request.headers.get("forwarded")
    return host in LOOPBACK and not forwarded


@router.websocket("/v1/console/stream")
async def console_stream(websocket: WebSocket):
    """Auth: the first message must be {"api_key": "..."} (browsers can't set headers on WebSockets)."""
    await websocket.accept()
    st = websocket.app.state
    if not _enabled(websocket):
        await websocket.close(code=4404)
        return
    try:
        hello = await asyncio.wait_for(websocket.receive_json(), 10)
    except Exception:
        await websocket.close(code=4401)
        return
    expected = st.settings.agent_api_key.get_secret_value()
    if not hmac.compare_digest(str(hello.get("api_key", "")), expected):
        await websocket.close(code=4401)
        return
    queue = st.console.subscribe()
    try:
        await websocket.send_json({
            "type": "snapshot", "sip": st.calls.status(), "agent_name": st.settings.agent_name,
            "backend_mode": st.settings.backend_mode, "events": st.console.history(),
        })  # fmt: skip
        receiver = asyncio.create_task(websocket.receive_text())  # notices the tab closing
        while True:
            getter = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait({getter, receiver}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                getter.cancel()
                break
            if getter in done:
                await websocket.send_json(getter.result())
            else:
                getter.cancel()
                await websocket.send_json({"type": "status", "sip": st.calls.status()})  # heartbeat
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        st.console.unsubscribe(queue)
        with contextlib.suppress(Exception):
            receiver.cancel()


class BrowserCallRequest(BaseModel):
    sdp: str = Field(min_length=10)
    type: str = "offer"
    purpose: Purpose = Purpose.BOOKING
    language: Language | None = None
    patient_phone: str | None = Field(default=DEMO_PATIENT_PHONE, description="Who Vinita should think is calling")
    appointment_id: str | None = Field(default=None, pattern=ULID_PATTERN)


@router.post("/v1/console/webrtc", dependencies=[Auth])
async def browser_call(request: Request, body: BrowserCallRequest):
    st = request.app.state
    if not _enabled(request):
        raise ApiError(404, "The console is disabled.")
    phone = normalize_ke_mobile(body.patient_phone) if body.patient_phone else None
    if body.patient_phone and not phone:
        raise ApiError(422, errors={"patient_phone": ["Use a Kenyan mobile number, e.g. 0712000003."]})
    appointment_id = body.appointment_id or (DEMO_SURVEY_APPOINTMENT_ID if body.purpose is Purpose.SURVEY else None)
    req = CallRequest(purpose=body.purpose, direction=Direction.INBOUND, patient_phone=phone, caller_id="browser",
                      appointment_id=appointment_id, language=body.language, reference="console")  # fmt: skip
    try:
        session, answer = await st.calls.start_browser_call(req, body.sdp)
    except CapacityError as exc:
        raise ApiError(429, "Vinita is on the maximum number of calls.") from exc
    return ok({"session_id": session.id, "sdp": answer, "type": "answer"}, "Connected to Vinita.")


@router.get("/v1/console/appointments", dependencies=[Auth])
async def survey_candidates(request: Request, days: int = 14):
    """Recently completed visits for the console's post-visit survey dropdown (newest first)."""
    st = request.app.state
    if not _enabled(request):
        raise ApiError(404, "The console is disabled.")
    try:
        visits = await st.backend_for("console-survey-list").recent_completed_appointments(days=max(1, min(days, 60)))
    except BackendError as exc:
        raise ApiError(502, f"Could not load appointments from the HMS: {exc.message}") from exc
    return ok(
        [
            {
                "id": a.id,
                "reference": a.reference,
                "patient_name": a.patient_name,
                "patient_phone": normalize_ke_mobile(a.patient_phone),
                "with": a.doctor_label,
                "department": a.department.name if a.department else None,
                "start_at": a.start_at.isoformat(),
            }
            for a in visits
        ]
    )
