"""In-memory session store. One process = one store; swap for Redis to scale horizontally."""

import hashlib
import hmac
import secrets
from datetime import timedelta

from voice_agent.ids import session_id
from voice_agent.sessions.models import (
    CallSession,
    CreateSessionRequest,
    Outcome,
    SessionStatus,
    now,
)


class CapacityError(Exception):
    pass


class TokenError(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SessionStore:
    def __init__(self, *, connect_timeout_secs: int, retention_secs: int, max_concurrent: int):
        self._sessions: dict[str, CallSession] = {}
        self._connect_timeout = timedelta(seconds=connect_timeout_secs)
        self._retention = timedelta(seconds=retention_secs)
        self._max_concurrent = max_concurrent

    def live_count(self) -> int:
        return sum(1 for s in self._sessions.values() if s.status is not SessionStatus.ENDED)

    def create(self, request: CreateSessionRequest) -> tuple[CallSession, str]:
        if self.live_count() >= self._max_concurrent:
            raise CapacityError
        token = secrets.token_urlsafe(24)
        session = CallSession(
            id=session_id(),
            request=request,
            token_hash=_hash(token),
            expires_at=now() + self._connect_timeout,
        )
        self._sessions[session.id] = session
        return session, token

    def get(self, sid: str) -> CallSession | None:
        return self._sessions.get(sid)

    def connect(self, sid: str, token: str) -> CallSession:
        """Validate the one-time media token and mark the session active."""
        session = self._sessions.get(sid)
        if session is None:
            raise KeyError(sid)
        if (
            session.status is not SessionStatus.PENDING
            or now() > session.expires_at
            or not hmac.compare_digest(session.token_hash, _hash(token))
        ):
            raise TokenError
        session.status = SessionStatus.ACTIVE
        session.connected_at = now()
        session.token_hash = ""  # single use
        return session

    @staticmethod
    def end(session: CallSession, outcome: Outcome) -> bool:
        """Mark ended. Returns False if it was already ended (idempotent)."""
        if session.status is SessionStatus.ENDED:
            return False
        session.status = SessionStatus.ENDED
        session.outcome = outcome
        session.ended_at = now()
        return True

    def sweep(self) -> list[CallSession]:
        """Expire never-connected sessions (returned, for webhooks) and forget old ended ones."""
        t = now()
        expired = []
        for s in list(self._sessions.values()):
            if s.status is SessionStatus.PENDING and t > s.expires_at:
                self.end(s, Outcome.NOT_CONNECTED)
                expired.append(s)
            elif s.status is SessionStatus.ENDED and s.ended_at and t - s.ended_at > self._retention:
                del self._sessions[s.id]
        return expired
