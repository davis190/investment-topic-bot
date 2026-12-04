"""Plain-text schedules → {days, time}. Deterministic first; a model fallback comes with topics (Phase 2).

  "daily" | "weekdays" | "weekly" | "weekly fri" | "M/W/F" | "mon wed fri 7am" | "tue,thu 14:30"
"""

from __future__ import annotations

import re

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_WORDS = {
    "m": "mon", "mo": "mon", "mon": "mon", "monday": "mon", "mondays": "mon",
    "t": "tue", "tu": "tue", "tue": "tue", "tues": "tue", "tuesday": "tue", "tuesdays": "tue",
    "w": "wed", "we": "wed", "wed": "wed", "wednesday": "wed", "wednesdays": "wed",
    "th": "thu", "r": "thu", "thu": "thu", "thur": "thu", "thurs": "thu", "thursday": "thu", "thursdays": "thu",
    "f": "fri", "fr": "fri", "fri": "fri", "friday": "fri", "fridays": "fri",
    "sa": "sat", "sat": "sat", "saturday": "sat", "saturdays": "sat",
    "su": "sun", "sun": "sun", "sunday": "sun", "sundays": "sun",
}
DEFAULT_TIME = "09:00"


class CadenceError(ValueError):
    pass


def _parse_time(tok: str) -> str | None:
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", tok)
    if not m or (m.group(2) is None and m.group(3) is None):
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= mi < 60):
        return None
    return f"{h:02d}:{mi:02d}"


def parse_cadence(text: str) -> dict:
    """Return {"days": [...], "time": "HH:MM"}; raises CadenceError if it can't be read."""
    s = text.lower().strip()
    s = re.sub(r"\b(at|on|every|each|and)\b", " ", s)
    s = re.sub(r"(\d)\s+(am|pm)\b", r"\1\2", s)
    tokens = [t for t in re.split(r"[\s,/&+]+", s) if t]
    days: list[str] = []
    time = None
    weekly = False
    for tok in tokens:
        t = _parse_time(tok)
        if t:
            time = t
        elif tok in ("daily", "day", "everyday"):
            days = list(DAYS)
        elif tok in ("weekdays", "weekday"):
            days = list(DAYS[:5])
        elif tok in ("weekends", "weekend"):
            days = ["sat", "sun"]
        elif tok in ("weekly", "week"):
            weekly = True
        elif tok in _DAY_WORDS:
            days.append(_DAY_WORDS[tok])
        elif re.fullmatch(r"[mtwrfsu]+", tok) and len(tok) > 1 and tok not in ("su",):   # "mwf", "tr"
            days.extend(_DAY_WORDS[c] for c in tok)
        else:
            raise CadenceError(f"couldn't read `{tok}` in “{text}”")
    if weekly and not days:
        days = ["mon"]
    if not days:
        raise CadenceError(f"no days in “{text}” — try `daily`, `weekdays`, `M/W/F`, `weekly fri`")
    ordered = [d for d in DAYS if d in set(days)]
    return {"days": ordered, "time": time or DEFAULT_TIME}


def describe(c: dict) -> str:
    days = c["days"]
    if days == list(DAYS):
        when = "Every day"
    elif days == list(DAYS[:5]):
        when = "Weekdays"
    else:
        when = "/".join(d.capitalize() for d in days)
    h, m = map(int, c["time"].split(":"))
    return f"{when} at {(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'} CT"


def normalize(text: str) -> str:
    """Store cadences as short canonical text so the registry stays human-readable."""
    c = parse_cadence(text)
    if c["days"] == list(DAYS) and c["time"] == DEFAULT_TIME:
        return "daily"
    if c["days"] == list(DAYS[:5]) and c["time"] == DEFAULT_TIME:
        return "weekdays"
    if c["days"] == ["mon"] and c["time"] == DEFAULT_TIME and "week" in text.lower():
        return "weekly"
    return f"{'/'.join(c['days'])} {c['time']}"


def resolve(stored: str) -> dict:
    """Stored canonical text → {days, time}. `weekly` means Saturday for companies (weekly review)."""
    if stored == "weekly":
        return {"days": ["sat"], "time": DEFAULT_TIME}
    return parse_cadence(stored)


def is_due(stored: str, weekday: str, hhmm: str) -> bool:
    c = resolve(stored)
    return weekday in c["days"] and hhmm == c["time"]
