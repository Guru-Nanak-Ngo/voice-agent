"""Minimal Pingram REST client (pingram.io, formerly NotificationAPI): one email and one SMS endpoint.

POST {base}/email  {type, to, subject, html, fromName?, fromAddress?, replyToAddresses?, schedule?}
POST {base}/sms    {type, to, message, from?, schedule?}
Authorization: Bearer <secret key, pingram_sk_...>
200 -> {"trackingId": "...", "messages": [warnings]}
4xx/5xx -> {"trackingId": "...", "error": {"code", "message", "fix"}}
"""

from datetime import datetime
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://api.pingram.io"


class PingramError(Exception):
    def __init__(self, status: int | None, message: str, code: str | None = None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


class PingramClient:
    def __init__(self, client: httpx.AsyncClient, *, api_key: str, base_url: str = DEFAULT_BASE_URL):
        self._client, self._key, self._base = client, api_key, base_url.rstrip("/")

    async def _post(self, path: str, body: dict[str, Any]) -> str:
        body = {k: v for k, v in body.items() if v not in (None, "", [])}
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        try:
            r = await self._client.post(f"{self._base}{path}", json=body, headers=headers, timeout=15.0)
        except httpx.HTTPError as exc:
            raise PingramError(None, f"Pingram unreachable: {exc.__class__.__name__}") from exc
        try:
            payload = r.json()
        except ValueError:
            payload = {}
        if r.status_code >= 400:
            err = payload.get("error") or {}
            raise PingramError(
                r.status_code, err.get("message") or f"Pingram returned {r.status_code}", err.get("code")
            )
        return payload.get("trackingId") or ""

    async def send_email(
        self,
        *,
        type: str,
        to: str,
        subject: str,
        html: str,
        from_name: str | None = None,
        from_address: str | None = None,
        reply_to: str | None = None,
        schedule: datetime | None = None,
    ) -> str:
        return await self._post(
            "/email",
            {
                "type": type,
                "to": to,
                "subject": subject,
                "html": html,
                "fromName": from_name,
                "fromAddress": from_address,
                "replyToAddresses": [reply_to] if reply_to else None,
                "schedule": schedule.isoformat() if schedule else None,
            },
        )

    async def send_sms(
        self, *, type: str, to: str, message: str, sender: str | None = None, schedule: datetime | None = None
    ) -> str:
        return await self._post(
            "/sms",
            {
                "type": type,
                "to": to,
                "message": message,
                "from": sender,
                "schedule": schedule.isoformat() if schedule else None,
            },
        )
