"""WebRTC media for a SIP call: answer Asterisk's SDP offer with Pipecat's aiortc-based transport."""

from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport

# Pipeline audio rate for SIP/WebRTC calls. Asterisk may send Opus (48 kHz) or PCMU (8 kHz);
# the transport resamples to this, and 16 kHz is the sweet spot for speech recognition.
SIP_SAMPLE_RATE = 16000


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
    return conn, answer["sdp"]


def build_transport(conn: SmallWebRTCConnection) -> SmallWebRTCTransport:
    return SmallWebRTCTransport(
        webrtc_connection=conn,
        params=TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=SIP_SAMPLE_RATE,
            audio_out_sample_rate=SIP_SAMPLE_RATE,
        ),
    )
