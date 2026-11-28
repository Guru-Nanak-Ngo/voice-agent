"""In-process live event bus for the developer console (/console).

Every call publishes what it does (transcripts, Vinita's replies, flow steps, tool calls, triage
verdicts, transfers, outcomes). The console subscribes over a WebSocket. Events contain patient
speech, so the console is off unless CONSOLE_ENABLED=true and needs the agent API key.
"""

import asyncio
from collections import deque
from typing import Any

from voice_agent.sessions.models import now

MAX_HISTORY = 2000
SUBSCRIBER_QUEUE = 1000


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_jsonable(v) for v in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    return str(value)


class ConsoleBus:
    def __init__(self, *, enabled: bool = True, history: int = MAX_HISTORY):
        self.enabled = enabled
        self._history: deque[dict] = deque(maxlen=history)
        self._subscribers: set[asyncio.Queue] = set()

    def publish(self, session_id: str | None, type_: str, *, ephemeral: bool = False, **data: Any) -> None:
        """ephemeral events (voice levels) go to live viewers only, never into history."""
        if not self.enabled:
            return
        event = {"ts": now().isoformat(), "session_id": session_id, "type": type_, **_jsonable(data)}
        if not ephemeral:
            self._history.append(event)
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:  # a stuck browser tab must never slow a call down
                pass

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def history(self) -> list[dict]:
        return list(self._history)
