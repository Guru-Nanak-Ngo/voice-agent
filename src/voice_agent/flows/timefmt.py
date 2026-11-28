"""Spoken times for Kenyan callers.

Kiswahili uses the Swahili clock, which runs 6 hours behind the 24-hour clock: the day starts at sunrise,
so 07:00 is "saa moja asubuhi" and 10:30 is "saa nne na nusu asubuhi". Reading "10:30" literally
("saa kumi na nusu") would mean 16:30 to a Swahili speaker, i.e. the wrong appointment time. The
conversion is arithmetic, so it is done here in code, not left to the LLM.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")

_SW_HOURS = ["sita", "saba", "nane", "tisa", "kumi", "kumi na moja", "kumi na mbili",
             "moja", "mbili", "tatu", "nne", "tano"]  # fmt: skip  # index = 24h hour % 12
_SW_DAYS = ["Jumatatu", "Jumanne", "Jumatano", "Alhamisi", "Ijumaa", "Jumamosi", "Jumapili"]
_SW_MONTHS = ["Januari", "Februari", "Machi", "Aprili", "Mei", "Juni", "Julai", "Agosti", "Septemba",
              "Oktoba", "Novemba", "Desemba"]  # fmt: skip


def _sw_period(hour: int) -> str:
    if 4 <= hour < 12:
        return "asubuhi"
    if 12 <= hour < 16:
        return "mchana"
    if 16 <= hour < 19:
        return "jioni"
    return "usiku"


def swahili_time(dt: datetime) -> str:
    """'saa nne na nusu asubuhi' for 10:30 EAT."""
    local = dt.astimezone(NAIROBI) if dt.tzinfo else dt
    hour, minute = local.hour, local.minute
    if minute == 45:  # "quarter to" the next hour
        nxt = (hour + 1) % 24
        return f"saa {_SW_HOURS[nxt % 12]} kasorobo {_sw_period(nxt)}"
    tail = {0: "", 15: " na robo", 30: " na nusu"}.get(minute, f" na dakika {minute}")
    return f"saa {_SW_HOURS[hour % 12]}{tail} {_sw_period(hour)}"


def swahili_datetime(dt: datetime) -> str:
    """'Jumanne, tarehe 2 Desemba, saa nne na nusu asubuhi'."""
    local = dt.astimezone(NAIROBI) if dt.tzinfo else dt
    return f"{_SW_DAYS[local.weekday()]}, tarehe {local.day} {_SW_MONTHS[local.month - 1]}, {swahili_time(local)}"


def english_datetime(dt: datetime) -> str:
    """'Tuesday 2 December, 10:30 am'."""
    local = dt.astimezone(NAIROBI) if dt.tzinfo else dt
    return local.strftime("%A %-d %B, %-I:%M %p").replace("AM", "am").replace("PM", "pm")


def spoken(dt: datetime) -> dict[str, str]:
    """Both spoken forms, for function results the LLM reads out."""
    return {"en": english_datetime(dt), "sw": swahili_datetime(dt)}
