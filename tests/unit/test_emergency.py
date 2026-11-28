import pytest

from voice_agent.safety.emergency import detect_emergency


@pytest.mark.parametrize(
    "text",
    [
        "My father has chest pain since morning",
        "she CAN'T BREATHE properly",
        "mujhe seene mein dard ho raha hai",
        "उसे सांस नहीं आ रही",
        "ਮੇਰੀ ਮਾਂ ਬੇਹੋਸ਼ ਹੋ ਗਈ",
    ],
)
def test_detects_red_flags(text):
    assert detect_emergency(text)


@pytest.mark.parametrize(
    "text",
    [
        "I want to book an appointment with the skin doctor",
        "Tuesday morning fits my schedule",
        "मुझे अपॉइंटमेंट बुक करनी है",
    ],
)
def test_ignores_routine_requests(text):
    assert detect_emergency(text) is None
