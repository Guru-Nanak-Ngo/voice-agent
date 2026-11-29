"""HTTP API used by the backend. Contract: docs/agent-api.md.

Vinita owns the phone line (SIP extension on the hospital PBX). Inbound calls need no API call:
she answers them herself. The backend asks her to place outbound calls (e.g. post-visit surveys).
"""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from voice_agent import __version__
from voice_agent.api.envelope import ApiError, envelope, ok
from voice_agent.followups.models import FollowUpRequest
from voice_agent.followups.service import AlreadySent
from voice_agent.sessions.models import CallSession, HangupRequest, Outcome, PlaceCallRequest, SessionStatus
from voice_agent.sessions.store import CapacityError
from voice_agent.telephony.service import NotRegistered, NumberBusy

router = APIRouter(prefix="/v1")


def require_api_key(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
    expected = request.app.state.settings.agent_api_key.get_secret_value()
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(token, expected):
        raise ApiError(401)


Auth = Depends(require_api_key)


def _session_or_404(request: Request, session_id: str) -> CallSession:
    session = request.app.state.store.get(session_id)
    if session is None:
        raise ApiError(404)
    return session


@router.get("/health")
async def health(request: Request):
    st = request.app.state
    return ok(
        {
            "name": st.settings.app_name,
            "version": "v1",
            "build": __version__,
            "active_sessions": st.store.live_count(),
            "backend_mode": st.settings.backend_mode,
            "sip": st.calls.status(),
            "followups": st.followups.enabled,
        }
    )


@router.post("/calls", dependencies=[Auth], status_code=201)
async def place_call(request: Request, body: PlaceCallRequest):
    st = request.app.state
    try:
        session = st.calls.place_call(body.to_call_request())
    except NotRegistered as exc:
        raise ApiError(503, "Vinita's phone line is not registered with the PBX. Try again shortly.") from exc
    except NumberBusy as exc:
        return JSONResponse(
            envelope(exc.session.public(), "Vinita is already on a call with this number.", success=False),
            status_code=409,
        )
    except CapacityError as exc:
        raise ApiError(429, "Vinita is on the maximum number of calls. Try again shortly.") from exc
    return ok(session.public(), "Calling.", 201)


@router.get("/calls/{session_id}", dependencies=[Auth])
async def get_call(request: Request, session_id: str):
    return ok(_session_or_404(request, session_id).public())


@router.post("/calls/{session_id}/hangup", dependencies=[Auth], status_code=202)
async def hangup(request: Request, session_id: str, body: HangupRequest | None = None):
    st = request.app.state
    session = _session_or_404(request, session_id)
    if session.status is SessionStatus.ENDED:
        raise ApiError(409, "Call already ended.")
    if not await st.calls.hangup(session):  # still dialling: just stop tracking it
        await st.finish(session, Outcome.NO_ACTION)
    return ok(None, "Hangup requested.", 202)


@router.post("/followups", dependencies=[Auth], status_code=201)
async def send_followup(request: Request, body: FollowUpRequest):
    """Discharge follow-up: email and/or SMS to the patient through Pingram (docs/followups.md)."""
    service = request.app.state.followups
    if not service.enabled:
        raise ApiError(503, "Follow-up messages are not configured (PINGRAM_API_KEY).")
    try:
        result = await service.send(body)
    except AlreadySent as exc:
        return JSONResponse(
            envelope(exc.result, "A follow-up was already sent for this visit.", success=False), status_code=409
        )
    if not result["delivered"]:
        return JSONResponse(envelope(result, "The follow-up could not be sent.", success=False), status_code=502)
    return ok(result, "Follow-up scheduled." if body.send_at else "Follow-up sent.", 201)
