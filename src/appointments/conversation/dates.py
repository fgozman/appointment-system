"""Date phrases → a local-day range in the company time zone (SPEC 12.1 `resolve_and_match`).

Parts of day follow SPEC 10.2: morning < 12:00 ≤ afternoon < 17:00 ≤ evening (to midnight).
A phrase with a part of day but no day means today. A clock time ("10:30", "la 10 și 30",
"2:30 pm") is taken out first and becomes the wanted start on that day. `dateparser` reads the
day (Romanian or English, numeric dates day first); a few Romanian words it lacks are
rewritten first.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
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
    (r"\b(\d{1,2})\.(\d{1,2})\b(?!\.\d)", r"\1/\2"),  # "12.03": a day, not 12:03
]
_SETTINGS = {"PREFER_DATES_FROM": "future", "RETURN_AS_TIMEZONE_AWARE": False, "DATE_ORDER": "DMY"}
_AT = r"(?:\b(?:at|hour|la|ora|orele|ore)\s+)"
_MONTHS = r"(?:ian|feb|mar|apr|mai|may|iun|jun|iul|jul|aug|sep|oct|noi|nov|dec)"
_CLOCK = re.compile(
    rf"{_AT}?\b(?P<h1>\d{{1,2}})(?::|h)(?P<m1>\d{{2}})\b\s*(?P<ap1>am|pm)?"  # 10:30, 10h30
    rf"|{_AT}(?P<h2>\d{{1,2}})\.(?P<m2>\d{{2}})\b"  # la 9.15
    rf"|{_AT}?\b(?P<h3>\d{{1,2}})\s+(?:si|and)\s+(?P<m3>\d{{1,2}})\b(?:\s+(?:de\s+)?min\w*)?"
    rf"|{_AT}?\b(?P<h4>\d{{1,2}})\s*(?P<ap4>am|pm)\b"  # 2 pm
    rf"|{_AT}(?P<h5>\d{{1,2}})\b(?![./-]\d|\s*(?:de\s+)?{_MONTHS})"  # la 14 (not "la 5 martie")
)
_DANGLING = re.compile(r"\s*\b(?:at|hour|la|ora|orele|ore)$")  # left after the time is taken
_TIME_TEXT = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class Wanted:
    """`[start, end)` of the wanted local day (or its part); `at` the exact start if said."""

    start: datetime
    end: datetime
    at: datetime | None = None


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


def split_time(phrase: str) -> tuple[str, time | None]:
    """The phrase without its clock time, and that time (None when there is none)."""
    found = _CLOCK.search(phrase)
    if found is None:
        return phrase, None
    groups = found.groupdict()
    n = next(i for i in "12345" if groups[f"h{i}"] is not None)
    hour, minute = int(groups[f"h{n}"]), int(groups.get(f"m{n}") or 0)
    meridiem = groups.get(f"ap{n}")
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    rest = " ".join((phrase[: found.start()] + " " + phrase[found.end() :]).split())
    rest = _DANGLING.sub("", rest)
    if hour > 23 or minute > 59:
        return rest, None
    return rest, time(hour, minute)


def parse_clock(value: str | None) -> time | None:
    """The model's `HH:MM`, or None."""
    found = _TIME_TEXT.match(value or "")
    return time(int(found.group(1)), int(found.group(2))) if found else None


def parse_day(phrase: str, now: datetime, tz: ZoneInfo) -> date | None:
    text = phrase
    for pattern, replacement in _REWRITES:
        text = re.sub(pattern, replacement, text)
    if not text.strip():
        return None
    base = now.astimezone(tz).replace(tzinfo=None)
    found = _parse(text, base, "future")
    if found is None:
        return None
    if found.year == base.year + 1 and _parse(text, base, "current_period") == base.date():
        return base.date()  # dateparser counts today's date ("16 December") as past
    return found


def _parse(text: str, base: datetime, prefer: str) -> date | None:
    settings = {**_SETTINGS, "PREFER_DATES_FROM": prefer, "RELATIVE_BASE": base}
    found = dateparser.parse(text, languages=["ro", "en"], settings=settings)
    return found.date() if found else None


def resolve_range(
    phrase: str | None, part_of_day: str | None, now: datetime, tz: ZoneInfo
) -> tuple[datetime, datetime] | None:
    """`[start, end)` in `tz`, or None when there is no day (or it cannot be read)."""
    found = resolve_wanted(phrase, part_of_day, None, now, tz)
    return None if found is None else (found.start, found.end)


def resolve_wanted(
    phrase: str | None,
    part_of_day: str | None,
    clock: str | None,
    now: datetime,
    tz: ZoneInfo,
    day: date | None = None,
    listed: Sequence[datetime] = (),
) -> Wanted | None:
    """The wanted range and start. `clock` is the model's `HH:MM` (else the time in the
    phrase). A time without a day falls on the day of the `listed` slot starts (the first
    listed day with a slot at that time, else the first listed day), else on `day` (the day
    already being discussed), else today. None when there is no day and no time, or the
    day cannot be read."""
    without_part, said_part = split_part_of_day(phrase or "")
    rest, said_time = split_time(without_part)
    part = part_of_day or said_part
    at = parse_clock(clock) or said_time
    if rest:
        found_day = parse_day(rest, now, tz)
        if found_day is None:
            return None
    elif at is not None and listed:
        found_day = _listed_day(listed, at, tz)
    elif part is not None or at is not None:
        found_day = day if at is not None and day is not None else now.astimezone(tz).date()
    else:
        return None
    if at is not None:
        if part in ("afternoon", "evening") and at.hour < 12:
            at = at.replace(hour=at.hour + 12)  # "seara la 7" is 19:00
        return Wanted(
            _at(found_day, 0, tz), _at(found_day, 24, tz), datetime.combine(found_day, at, tz)
        )
    start_hour, end_hour = BOUNDS[part] if part else (0, 24)
    return Wanted(_at(found_day, start_hour, tz), _at(found_day, end_hour, tz))


def day_range(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The local day `[00:00, next 00:00)` in `tz`."""
    return _at(day, 0, tz), _at(day, 24, tz)


def _listed_day(listed: Sequence[datetime], at: time, tz: ZoneInfo) -> date:
    starts = sorted(s.astimezone(tz) for s in listed)
    same = next((s for s in starts if s.time() == at), starts[0])
    return same.date()


def _at(day: date, hour: int, tz: ZoneInfo) -> datetime:
    if hour == 24:
        return datetime.combine(day + timedelta(days=1), time(0), tz)
    return datetime.combine(day, time(hour), tz)
