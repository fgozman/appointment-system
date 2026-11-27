"""Fuzzy name matching for services and resources (SPEC 12.1 `resolve_and_match`).

Each word of the client's text (accents dropped, case folded) is compared with each word of
a name; a word close enough (or a prefix of at least 4 letters, "cardio") adds its score.
The best-scoring names win; names within 10 % of the best are equally likely (a list).
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass

from rapidfuzz import fuzz

WORD_MATCH = 75.0
TIE = 0.9


@dataclass(frozen=True)
class Named:
    id: uuid.UUID
    name: str


def words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return [w for w in re.findall(r"[a-z0-9]+", plain) if len(w) >= 3]


def _similarity(word: str, name_word: str) -> float:
    if len(word) >= 4 and name_word.startswith(word):
        return 95.0
    return fuzz.ratio(word, name_word)


def score(text: str, name: str) -> float:
    name_words = words(name)
    total = 0.0
    for word in words(text):
        best = max((_similarity(word, w) for w in name_words), default=0.0)
        if best >= WORD_MATCH:
            total += best
    return total


def fuzzy_match(text: str, items: list[Named]) -> list[Named]:
    """The best match alone, the tied best matches in their given order, or nothing."""
    scored = [(score(text, item.name), item) for item in items]
    best = max((s for s, _ in scored), default=0.0)
    if best == 0:
        return []
    return [item for s, item in scored if s >= best * TIE]
