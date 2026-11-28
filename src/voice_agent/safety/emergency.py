"""Keyword backstop for medical emergencies (the LLM also has a report_emergency tool).

Deliberately over-inclusive: a false positive costs a transfer to staff; a miss can cost a life.
Kenya: national emergency numbers are 999 and 112 (free on all networks).
"""

import re

EMERGENCY_MESSAGE = {
    "en": "This sounds like an emergency. Please call 999 or 112, or come to our emergency department right away. "
    "I am connecting you to our staff now.",
    "sw": "Hii inaonekana kuwa dharura. Tafadhali piga 999 au 112, au fika kwenye idara yetu ya dharura mara moja. "
    "Ninakuunganisha na wafanyakazi wetu sasa hivi.",
}

RED_FLAGS = [
    # English
    "chest pain", "heart attack", "can't breathe", "cannot breathe", "not breathing", "difficulty breathing",
    "unconscious", "fainted", "collapsed", "heavy bleeding", "bleeding a lot", "stroke", "seizure", "convulsion",
    "suicide", "kill myself", "overdose", "poisoned", "severe pain",
    # Swahili (incl. common spellings)
    "maumivu ya kifua", "kifua kinauma", "shambulio la moyo", "mshtuko wa moyo",
    "siwezi kupumua", "hawezi kupumua", "hapumui", "anapumua kwa shida", "kupumua kwa shida",
    "amezimia", "hajitambui", "amepoteza fahamu", "ameanguka",
    "damu nyingi", "anavuja damu", "anatoka damu nyingi",
    "kiharusi", "kifafa", "degedege",
    "kujiua", "nataka kufa", "amekunywa sumu", "amemeza sumu", "maumivu makali",
]  # fmt: skip

_PATTERN = re.compile("|".join(re.escape(k) for k in sorted(RED_FLAGS, key=len, reverse=True)))


def detect_emergency(text: str) -> str | None:
    """Return the matched red-flag phrase, or None."""
    m = _PATTERN.search(text.lower().replace("’", "'"))
    return m.group(0) if m else None
