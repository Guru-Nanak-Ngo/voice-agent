"""Keyword backstop for medical emergencies (the LLM also has a report_emergency tool).

Deliberately over-inclusive: a false positive costs a transfer to staff; a miss can cost a life.
"""

import re

EMERGENCY_MESSAGE = {
    "en": "This sounds like an emergency. Please call 112 or come to our emergency department right away. "
    "I am connecting you to our staff now.",
    "hi": "यह आपातकाल लगता है। कृपया तुरंत 112 पर कॉल करें या हमारे इमरजेंसी विभाग में आएं। मैं आपको अभी हमारे स्टाफ से जोड़ रही हूँ।",
    "pa": "ਇਹ ਐਮਰਜੈਂਸੀ ਲੱਗਦੀ ਹੈ। ਕਿਰਪਾ ਕਰਕੇ ਤੁਰੰਤ 112 'ਤੇ ਕਾਲ ਕਰੋ ਜਾਂ ਸਾਡੇ ਐਮਰਜੈਂਸੀ ਵਿਭਾਗ ਵਿੱਚ ਆਓ। ਮੈਂ ਤੁਹਾਨੂੰ ਹੁਣੇ ਸਾਡੇ ਸਟਾਫ ਨਾਲ ਜੋੜ ਰਹੀ ਹਾਂ।",
}

RED_FLAGS = [
    # English
    "chest pain",
    "heart attack",
    "can't breathe",
    "cannot breathe",
    "not breathing",
    "difficulty breathing",
    "unconscious",
    "fainted",
    "heavy bleeding",
    "bleeding a lot",
    "stroke",
    "seizure",
    "suicide",
    "kill myself",
    "overdose",
    "poisoned",
    "severe pain",
    # Hindi (romanised + Devanagari)
    "seene mein dard",
    "saans nahi",
    "saans lene mein",
    "behosh",
    "khoon beh",
    "dil ka daura",
    "सीने में दर्द",
    "सांस नहीं",
    "बेहोश",
    "खून बह",
    "दिल का दौरा",
    "आत्महत्या",
    "जहर",
    # Punjabi (romanised + Gurmukhi)
    "chhati vich dard",
    "saah nahi",
    "behosh ho",
    "khoon vag",
    "ਛਾਤੀ ਵਿੱਚ ਦਰਦ",
    "ਸਾਹ ਨਹੀਂ",
    "ਬੇਹੋਸ਼",
    "ਖੂਨ ਵਗ",
    "ਦਿਲ ਦਾ ਦੌਰਾ",
]

_PATTERN = re.compile("|".join(re.escape(k) for k in sorted(RED_FLAGS, key=len, reverse=True)))


def detect_emergency(text: str) -> str | None:
    """Return the matched red-flag phrase, or None."""
    m = _PATTERN.search(text.lower().replace("’", "'"))
    return m.group(0) if m else None
