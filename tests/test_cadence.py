import pytest

from invbot.watches.cadence import CadenceError, describe, is_due, normalize, parse_cadence


@pytest.mark.parametrize("text,days,time", [
    ("daily", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "09:00"),
    ("weekdays", ["mon", "tue", "wed", "thu", "fri"], "09:00"),
    ("M/W/F", ["mon", "wed", "fri"], "09:00"),
    ("mwf 7am", ["mon", "wed", "fri"], "07:00"),
    ("Tue, Thu at 2:30 pm", ["tue", "thu"], "14:30"),
    ("weekly", ["mon"], "09:00"),
    ("weekly fri 8am", ["fri"], "08:00"),
    ("every monday and friday", ["mon", "fri"], "09:00"),
    ("tr 12am", ["tue", "thu"], "00:00"),
])
def test_parse(text, days, time):
    assert parse_cadence(text) == {"days": days, "time": time}


@pytest.mark.parametrize("bad", ["sometimes", "9am", "fortnightly"])
def test_rejects(bad):
    with pytest.raises(CadenceError):
        parse_cadence(bad)


def test_normalize_and_due():
    assert normalize("daily") == "daily"
    assert normalize("M/W/F 7am") == "mon/wed/fri 07:00"
    assert is_due("mon/wed/fri 07:00", "wed", "07:00")
    assert not is_due("mon/wed/fri 07:00", "tue", "07:00")
    assert is_due("weekly", "sat", "09:00")      # company weekly = Saturday review
    assert describe(parse_cadence("M/W/F")) == "Mon/Wed/Fri at 9:00 AM CT"
