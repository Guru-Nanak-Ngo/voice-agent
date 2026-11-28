import time

import httpx
import respx

from voice_agent.events.webhooks import WebhookSender, sign, verify

from conftest import make_session

URL = "http://backend.test/api/v1/voice/webhooks"


def test_sign_and_verify_roundtrip():
    ts = int(time.time())
    sig = sign("s3cret", ts, b'{"a":1}')
    assert sig.startswith("sha256=")
    assert verify("s3cret", str(ts), b'{"a":1}', sig)
    assert not verify("s3cret", str(ts), b'{"a":2}', sig)
    assert not verify("other", str(ts), b'{"a":1}', sig)
    assert not verify("s3cret", str(ts - 1000), b'{"a":1}', sign("s3cret", ts - 1000, b'{"a":1}'))


@respx.mock
async def test_retries_server_errors_then_succeeds():
    route = respx.post(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200)])
    async with httpx.AsyncClient() as client:
        resp = await WebhookSender(URL, "s", client, retry_delays=(0,)).send("session.started", make_session(), {})
    assert resp.status_code == 200 and route.call_count == 2
    first, second = route.calls[0].request, route.calls[1].request
    assert first.headers["X-Voice-Event-Id"] == second.headers["X-Voice-Event-Id"]  # same event, dedupe-able


@respx.mock
async def test_does_not_retry_client_errors():
    route = respx.post(URL).mock(return_value=httpx.Response(409))
    async with httpx.AsyncClient() as client:
        resp = await WebhookSender(URL, "s", client, retry_delays=(0, 0)).send("transfer.requested", make_session(), {})
    assert resp.status_code == 409 and route.call_count == 1


@respx.mock
async def test_notify_never_blocks_the_call_even_when_backend_is_down():
    import asyncio

    route = respx.post(URL).mock(side_effect=httpx.ConnectError("down"))
    async with httpx.AsyncClient() as client:
        sender = WebhookSender(URL, "s", client, retry_delays=(0.2, 0.2))
        t0 = time.monotonic()
        sender.notify("session.started", make_session(), {})
        assert time.monotonic() - t0 < 0.05  # returned at once; retries run in the background
        await sender.drain(wait_secs=2)
    await asyncio.sleep(0)
    assert route.call_count == 3
