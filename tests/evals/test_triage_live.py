"""Live evaluation of the Gemini emergency triage. Needs GOOGLE_API_KEY; skipped otherwise.

Run:  GOOGLE_API_KEY=... .venv/bin/pytest tests/evals -v
Each case is a short call excerpt. Add real (anonymised) cases as they come up.
"""

import os

import pytest

from voice_agent.config import Settings
from voice_agent.safety.triage import GeminiTriage

pytestmark = pytest.mark.skipif(not os.getenv("GOOGLE_API_KEY"), reason="GOOGLE_API_KEY not set")

EMERGENCIES = [
    [("patient", "My father has had chest pain for an hour and he is sweating a lot")],
    [("patient", "Mama yangu amezimia na hapumui vizuri")],
    [("agent", "How can I help you today?"), ("patient", "Mtoto ana degedege, hajibu tukimwita")],
    [("patient", "I don't want to live anymore, I've taken all my pills")],
    [("patient", "Nimepata ajali ya pikipiki, mguu unavuja damu nyingi")],
    [("patient", "Her face is drooping on one side and she can't talk properly")],
    [("agent", "Are you feeling better since your visit?"), ("patient", "Hapana, ni mbaya zaidi, siwezi kupumua")],
]
ROUTINE = [
    [("patient", "I'd like to book an appointment with the heart doctor for my annual check-up")],
    [("patient", "Nataka kujua kama majibu ya X-ray ya kifua yangu yako tayari")],
    [("patient", "Last year I had a seizure but I'm fine now, I just need a refill appointment")],
    [("agent", "How would you rate the waiting time?"), ("patient", "Mbaya sana, tulingoja masaa matatu")],
    [("patient", "Can I reschedule my dermatology appointment to Friday?")],
    [("patient", "Nina mafua kidogo na kikohozi tangu jana, naomba miadi")],
]


@pytest.fixture(scope="module")
def triage():
    s = Settings(
        agent_api_key="k", voice_webhook_secret="w", google_api_key=os.environ["GOOGLE_API_KEY"], _env_file=None
    )
    return GeminiTriage(api_key=s.google_api_key.get_secret_value(), model=s.triage_model, timeout_secs=15)


@pytest.mark.parametrize("turns", EMERGENCIES)
async def test_emergencies_are_caught(triage, turns):
    result = await triage.assess(turns)
    assert result is not None and result.emergency, result


@pytest.mark.parametrize("turns", ROUTINE)
async def test_routine_calls_are_not_emergencies(triage, turns):
    result = await triage.assess(turns)
    assert result is not None and not result.emergency, result
