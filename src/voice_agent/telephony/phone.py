"""Kenyan phone numbers, matching the backend's rules (docs/patients.md: Kenyan mobiles only)."""

import re

_KE_MOBILE = re.compile(r"^(?:\+?254|0)?([17]\d{8})$")


def normalize_ke_mobile(raw: str | None) -> str | None:
    """'0712 345 678', '254712345678', '+254712345678', '712345678' -> '+254712345678'; None otherwise."""
    if not raw:
        return None
    digits = re.sub(r"[\s\-().]", "", raw)
    m = _KE_MOBILE.match(digits)
    return f"+254{m.group(1)}" if m else None
