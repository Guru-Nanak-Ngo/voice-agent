"""WebRTC media bridge: adaptive resampling and codec logging."""

import numpy as np
from av import AudioFrame

from voice_agent.telephony.media import AdaptiveResampler, build_transport, negotiated_audio_codec


def _frame(rate: int, layout: str, samples: int) -> AudioFrame:
    ch = 2 if layout == "stereo" else 1
    f = AudioFrame.from_ndarray(np.zeros((1, samples * ch), dtype=np.int16), format="s16", layout=layout)
    f.sample_rate = rate
    return f


def test_adaptive_resampler_survives_format_change_mid_call():
    r = AdaptiveResampler("mono", 16000)
    out = r.resample(_frame(48000, "stereo", 960))  # 20 ms Opus decode
    out += r.resample(_frame(8000, "mono", 160))  # then 20 ms PCMU: plain PyAV would raise here
    out += r.resample(_frame(48000, "stereo", 960))
    assert out and all(f.sample_rate == 16000 and f.layout.name == "mono" for f in out)


def test_negotiated_codec_is_read_from_answer():
    sdp = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 0 101\r\na=rtpmap:0 PCMU/8000\r\na=rtpmap:101 telephone-event/8000\r\n"
    assert negotiated_audio_codec(sdp) == "PCMU/8000"
    assert negotiated_audio_codec("v=0\r\n") is None


async def test_transport_installs_adaptive_resampler_on_setup():
    from types import SimpleNamespace

    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

    transport = build_transport(SmallWebRTCConnection())
    client = transport._client
    await client.setup(transport._params, SimpleNamespace(audio_in_sample_rate=16000, audio_out_sample_rate=16000))
    assert isinstance(client._audio_in_resampler, AdaptiveResampler)
