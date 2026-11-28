"""ULID generation (lowercase, like the backend) and id helpers."""

import os
import time

_CROCKFORD = "0123456789abcdefghjkmnpqrstvwxyz"


def ulid() -> str:
    """26-char lowercase ULID: 48-bit ms timestamp + 80 random bits."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def session_id() -> str:
    return f"vs_{ulid()}"


def event_id() -> str:
    return f"evt_{ulid()}"
