import pytest

from voice_agent.safety.emergency import detect_emergency


@pytest.mark.parametrize(
    "text",
    [
        "My father has chest pain since morning",
        "she CAN'T BREATHE properly",
        "Nina maumivu ya kifua tangu asubuhi",
        "mama yangu amezimia",
        "mtoto ana degedege",
        "Baba hawezi kupumua vizuri",
    ],
)
def test_detects_red_flags(text):
    assert detect_emergency(text)


@pytest.mark.parametrize(
    "text",
    [
        "I want to book an appointment with the skin doctor",
        "Tuesday morning fits my schedule",
        "Nataka kupanga miadi na daktari wa ngozi",
        "Habari, naomba kubadilisha appointment yangu",
    ],
)
def test_ignores_routine_requests(text):
    assert detect_emergency(text) is None
