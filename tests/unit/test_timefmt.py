from datetime import datetime

import pytest

from voice_agent.flows.timefmt import NAIROBI, english_datetime, swahili_datetime, swahili_time


@pytest.mark.parametrize(("hhmm", "expected"), [
    ("07:00", "saa moja asubuhi"),
    ("10:30", "saa nne na nusu asubuhi"),
    ("10:15", "saa nne na robo asubuhi"),
    ("10:45", "saa tano kasorobo asubuhi"),
    ("12:00", "saa sita mchana"),
    ("13:00", "saa saba mchana"),
    ("16:30", "saa kumi na nusu jioni"),
    ("18:00", "saa kumi na mbili jioni"),
    ("19:00", "saa moja usiku"),
    ("11:45", "saa sita kasorobo mchana"),
    ("09:10", "saa tatu na dakika 10 asubuhi"),
])  # fmt: skip
def test_swahili_clock(hhmm, expected):
    h, m = map(int, hhmm.split(":"))
    assert swahili_time(datetime(2026, 12, 2, h, m, tzinfo=NAIROBI)) == expected


def test_full_spoken_forms_use_nairobi_time():
    from datetime import UTC

    dt = datetime(2026, 12, 2, 7, 30, tzinfo=UTC)  # 10:30 EAT
    assert swahili_datetime(dt) == "Jumatano, tarehe 2 Desemba, saa nne na nusu asubuhi"
    assert english_datetime(dt) == "Wednesday 2 December, 10:30 am"
