"""HTTP + WebSocket endpoints. Contract: docs/agent-api.md."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, WebSocket
from loguru import logger
from pipecat.runner.utils import parse_telephony_websocket

from voice_agent import __version__
from voice_agent.api.envelope import ApiError, ok
from voice_agent.flows.context import CallContext
from voice_agent.sessions.models import (
    CallSession,
    CreateSessionRequest,
    HangupRequest,
    Outcome,
    SessionStatus,
)
from voice_agent.sessions.store import CapacityError, TokenError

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
        }
    )


@router.post("/sessions", dependencies=[Auth], status_code=201)
async def create_session(request: Request, body: CreateSessionRequest):
    st = request.app.state
    try:
        session, token = st.store.create(body)
    except CapacityError as exc:
        raise ApiError(429, "Voice agent is at capacity. Route the call to reception.") from exc
    base = st.settings.public_ws_base_url.rstrip("/")
    return ok(
        {
            "session_id": session.id,
            "status": session.status.value,
            "stream_url": f"{base}/v1/media/{session.id}?token={token}",
            "expires_at": session.expires_at.isoformat(),
        },
        "Session created.",
        201,
    )


@router.get("/sessions/{session_id}", dependencies=[Auth])
async def get_session(request: Request, session_id: str):
    return ok(_session_or_404(request, session_id).public())


@router.post("/sessions/{session_id}/hangup", dependencies=[Auth], status_code=202)
async def hangup(request: Request, session_id: str, body: HangupRequest | None = None):
    session = _session_or_404(request, session_id)
    if session.status is SessionStatus.ENDED:
        raise ApiError(409, "Session already ended.")
    if session.status is SessionStatus.PENDING:
        await request.app.state.finish(session, Outcome.NO_ACTION)
    else:
        session.hangup_requested.set()
    return ok(None, "Hangup requested.", 202)


@router.websocket("/media/{session_id}")
async def media(websocket: WebSocket, session_id: str, token: str = ""):
    st = websocket.app.state
    await websocket.accept()
    try:
        session = st.store.connect(session_id, token)
    except KeyError:
        await websocket.close(code=4404)
        return
    except TokenError:
        await websocket.close(code=4401)
        return

    try:
        transport_type, call_data = await parse_telephony_websocket(websocket)
    except Exception as exc:  # provider closed or sent garbage
        logger.warning(f"{session.id}: could not parse provider handshake: {exc!r}")
        await st.finish(session, Outcome.FAILED)
        return
    if transport_type != session.request.provider.value:
        logger.warning(f"{session.id}: provider mismatch {transport_type} != {session.request.provider}")
        await websocket.close(code=4409)
        await st.finish(session, Outcome.FAILED)
        return

    ctx = CallContext(
        session=session, backend=st.backend_for(session.id), events=st.events, agent_name=st.settings.agent_name
    )
    await st.events.send(
        "session.started",
        session,
        {
            "purpose": session.request.purpose.value,
            "direction": session.request.direction.value,
            "provider": transport_type,
            "language": session.language.value if session.language else None,
        },
    )
    outcome = Outcome.FAILED
    try:
        await st.call_runner(websocket, call_data, ctx, st.settings)
        outcome = ctx.outcome or Outcome.NO_ACTION
    except Exception:
        logger.exception(f"{session.id}: call pipeline crashed")
    finally:
        await st.finish(session, outcome)
