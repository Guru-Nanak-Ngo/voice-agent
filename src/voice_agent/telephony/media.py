"""WebRTC media for a SIP call: answer Asterisk's SDP offer with Pipecat's aiortc-based transport."""

import re

from av import AudioResampler
from loguru import logger
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

# Pipeline audio rate for SIP/WebRTC calls. Asterisk may send Opus (48 kHz) or PCMU (8 kHz);
# the transport resamples to this, and 16 kHz is the sweet spot for speech recognition.
SIP_SAMPLE_RATE = 16000


def negotiated_audio_codec(answer_sdp: str) -> str | None:
    """'opus/48000/2' for the first payload type of the answer's audio m-line."""
    m = re.search(r"^m=audio \d+ \S+ (\d+)", answer_sdp, re.M)
    if not m:
        return None
    rtpmap = re.search(rf"^a=rtpmap:{m.group(1)} (\S+)", answer_sdp, re.M)
    return rtpmap.group(1) if rtpmap else m.group(1)


async def answer_offer(offer_sdp: str, *, stun_url: str | None) -> tuple[SmallWebRTCConnection, str]:
    """Create the WebRTC peer for an SDP offer. Returns (connection, answer_sdp).

    aiortc gathers ICE candidates before returning, so the answer is complete (no trickle ICE),
    which is what SIP expects.
    """
    conn = SmallWebRTCConnection(ice_servers=[stun_url] if stun_url else None)
    await conn.initialize(sdp=offer_sdp, type="offer")
    answer = conn.get_answer()
    if not answer:
        raise RuntimeError("WebRTC answer could not be created")
    logger.info(f"webrtc: answered, audio codec {negotiated_audio_codec(answer['sdp'])}")
    return conn, answer["sdp"]


class AdaptiveResampler:
    """Drop-in for PyAV's AudioResampler that survives format changes.

    PyAV locks a resampler to the first frame's format/layout/rate and raises
    "Frame does not match AudioResampler setup" when a later frame differs. Asterisk media can
    change mid-call (codec switch, mono/stereo decode), and Pipecat's SmallWebRTC reader stops
    reading audio for the rest of the call on that error, so Vinita would go deaf. This rebuilds
    the resampler whenever the input format changes.
    """

    def __init__(self, layout: str, rate: int):
        self._layout, self._rate = layout, rate
        self._key: tuple | None = None
        self._resampler: AudioResampler | None = None

    def resample(self, frame):
        key = (frame.format.name, frame.layout.name, frame.sample_rate)
        if key != self._key:
            if self._key is not None:
                logger.info(f"webrtc: incoming audio changed {self._key} -> {key}; rebuilding resampler")
            self._resampler = AudioResampler("s16", self._layout, self._rate)
            self._key = key
        return self._resampler.resample(frame)


def build_transport(conn: SmallWebRTCConnection) -> SmallWebRTCTransport:
    transport = SmallWebRTCTransport(
        webrtc_connection=conn,
        params=TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=SIP_SAMPLE_RATE,
            audio_out_sample_rate=SIP_SAMPLE_RATE,
        ),
    )
    # Pipecat builds a fixed AudioResampler in SmallWebRTCClient.setup(); swap in the adaptive one
    # right after (pipecat 1.17 internals, covered by tests/unit/test_media.py).
    client = transport._client
    original_setup = client.setup

    async def setup(params, frame_setup):
        await original_setup(params, frame_setup)
        client._audio_in_resampler = AdaptiveResampler(client._audio_in_layout, client._in_sample_rate)

    client.setup = setup
    return transport
