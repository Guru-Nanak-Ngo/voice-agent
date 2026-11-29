"""In-memory session store. One process = one store; swap for Redis to scale horizontally."""

from datetime import timedelta

from voice_agent.ids import session_id
from voice_agent.sessions.models import CallRequest, CallSession, Outcome, SessionStatus, now


class CapacityError(Exception):
    pass


class SessionStore:
    def __init__(self, *, connect_timeout_secs: int, retention_secs: int, max_concurrent: int):
        self._sessions: dict[str, CallSession] = {}
        self._connect_timeout = timedelta(seconds=connect_timeout_secs)
        self._retention = timedelta(seconds=retention_secs)
        self._max_concurrent = max_concurrent

    def live_count(self) -> int:
        return sum(1 for s in self._sessions.values() if s.status is not SessionStatus.ENDED)

    def live_with_phone(self, phone: str | None) -> CallSession | None:
        """A call still in progress (dialling or connected) with this number, if any."""
        if not phone:
            return None
        for s in self._sessions.values():
            if s.status is not SessionStatus.ENDED and s.request.patient_phone == phone:
                return s
        return None

    def create(self, request: CallRequest) -> CallSession:
        if self.live_count() >= self._max_concurrent:
            raise CapacityError
        session = CallSession(id=session_id(), request=request, expires_at=now() + self._connect_timeout)
        self._sessions[session.id] = session
        return session

    def get(self, sid: str) -> CallSession | None:
        return self._sessions.get(sid)

    @staticmethod
    def activate(session: CallSession) -> None:
        session.status = SessionStatus.ACTIVE
        session.connected_at = now()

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
        """Expire sessions stuck before connecting (returned, for webhooks) and forget old ended ones."""
        t = now()
        expired = []
        for s in list(self._sessions.values()):
            if s.status is SessionStatus.PENDING and t > s.expires_at:
                self.end(s, Outcome.NOT_CONNECTED)
                expired.append(s)
            elif s.status is SessionStatus.ENDED and s.ended_at and t - s.ended_at > self._retention:
                del self._sessions[s.id]
        return expired
