"""Signed webhooks to the backend. Contract: docs/webhooks.md."""

import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Sequence
from typing import Any

import httpx
from loguru import logger

from voice_agent.ids import event_id
from voice_agent.sessions.models import CallSession, now

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify(secret: str, timestamp: str, body: bytes, signature: str, *, tolerance: int = 300) -> bool:
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(time.time() - ts) > tolerance:
        return False
    return hmac.compare_digest(sign(secret, ts, body), signature)


class WebhookSender:
    def __init__(
        self,
        url: str,
        secret: str,
        client: httpx.AsyncClient,
        *,
        retry_delays: Sequence[float] = (1, 5, 25),
    ):
        self._url, self._secret, self._client = url, secret, client
        self._delays = tuple(retry_delays)
        self._background: set[asyncio.Task] = set()

    def build(self, event: str, session: CallSession, data: dict[str, Any]) -> tuple[str, bytes]:
        eid = event_id()
        payload = {
            "event_id": eid,
            "event": event,
            "occurred_at": now().isoformat(),
            "session_id": session.id,
            "reference": session.reference,
            "direction": session.request.direction.value,
            "data": data,
        }
        return eid, json.dumps(payload, separators=(",", ":"), default=str).encode()

    async def send(self, event: str, session: CallSession, data: dict[str, Any]) -> httpx.Response | None:
        """POST the event; retry 5xx/408/429/network errors. Returns last response (None if unreachable)."""
        eid, body = self.build(event, session, data)
        response: httpx.Response | None = None
        for attempt in range(len(self._delays) + 1):
            ts = int(time.time())
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Voice-Event": event,
                "X-Voice-Event-Id": eid,
                "X-Voice-Timestamp": str(ts),
                "X-Voice-Signature": sign(self._secret, ts, body),
                "X-Request-Id": session.id,
            }
            try:
                response = await self._client.post(self._url, content=body, headers=headers, timeout=5.0)
                if response.status_code not in RETRYABLE_STATUS:
                    return response
            except httpx.HTTPError as exc:
                logger.warning(f"webhook {event} attempt {attempt + 1} failed: {exc!r}")
            if attempt < len(self._delays):
                await asyncio.sleep(self._delays[attempt])
        logger.error(f"webhook {event} for {session.id} gave up after {len(self._delays) + 1} attempts")
        return response

    def notify(self, event: str, session: CallSession, data: dict[str, Any]) -> None:
        """Send in the background. Never blocks a live call: retries (up to ~31 s) happen off the call path."""
        task = asyncio.create_task(self.send(event, session, data))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def drain(self, wait_secs: float = 10) -> None:
        """On shutdown: give queued webhooks a chance to finish."""
        if self._background:
            await asyncio.wait(set(self._background), timeout=wait_secs)
