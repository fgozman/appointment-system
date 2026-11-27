"""Date phrases → a local-day range in the company time zone (SPEC 12.1 `resolve_and_match`).

Parts of day follow SPEC 10.2: morning < 12:00 ≤ afternoon < 17:00 ≤ evening (to midnight).
A phrase with a part of day but no day means today. `dateparser` reads the day (Romanian or
English); a few Romanian words it lacks are rewritten first.
"""

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import dateparser

PartOfDay = str
BOUNDS: dict[str, tuple[int, int]] = {
    "morning": (0, 12),
    "afternoon": (12, 17),
    "evening": (17, 24),
}
_PARTS = [
    ("evening", r"\b(in the evening|evening|tonight|diseara|seara|la seara)\b"),
    ("afternoon", r"\b(in the afternoon|afternoon|dupa[- ]amiaza|dupa[- ]masa)\b"),
    ("morning", r"\b(in the morning|morning|dimineata|de dimineata)\b"),
]
_TODAY_WORDS = {"tonight", "diseara"}
_REWRITES = [
    (r"\bpoimaine\b", "in 2 days"),
    (r"\b(astazi|azi)\b", "today"),
    (r"^pe\s+", ""),
    (r"^on\s+", ""),
]
_SETTINGS = {"PREFER_DATES_FROM": "future", "RETURN_AS_TIMEZONE_AWARE": False}


def _ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip()


def split_part_of_day(phrase: str) -> tuple[str, str | None]:
    """The phrase without its part-of-day words, and that part of day."""
    text = _ascii(phrase)
    for part, pattern in _PARTS:
        found = re.search(pattern, text)
        if found:
            rest = text[: found.start()] + text[found.end() :]
            if found.group(0) in _TODAY_WORDS:
                rest = f"{rest} today"
            return " ".join(rest.split()), part
    return " ".join(text.split()), None


def parse_day(phrase: str, now: datetime, tz: ZoneInfo) -> date | None:
    text = phrase
    for pattern, replacement in _REWRITES:
        text = re.sub(pattern, replacement, text)
    if not text.strip():
        return None
    base = now.astimezone(tz).replace(tzinfo=None)
    found = dateparser.parse(
        text, languages=["ro", "en"], settings={**_SETTINGS, "RELATIVE_BASE": base}
    )
    return found.date() if found else None


def resolve_range(
    phrase: str | None, part_of_day: str | None, now: datetime, tz: ZoneInfo
) -> tuple[datetime, datetime] | None:
    """`[start, end)` in `tz`, or None when there is no day (or it cannot be read)."""
    rest, said_part = split_part_of_day(phrase or "")
    part = part_of_day or said_part
    if rest:
        day = parse_day(rest, now, tz)
        if day is None:
            return None
    elif part is not None:
        day = now.astimezone(tz).date()
    else:
        return None
    start_hour, end_hour = BOUNDS[part] if part else (0, 24)
    return _at(day, start_hour, tz), _at(day, end_hour, tz)


def _at(day: date, hour: int, tz: ZoneInfo) -> datetime:
    if hour == 24:
        return datetime.combine(day + timedelta(days=1), time(0), tz)
    return datetime.combine(day, time(hour), tz)
