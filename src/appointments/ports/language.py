"""Language detection (SPEC 4.3 `LanguageDetector`, 12.1 `detect_language`)."""

from typing import Protocol


class LanguageDetector(Protocol):
    def detect(self, text: str) -> tuple[str | None, float]:
        """ISO 639-1 code and confidence 0-1; `(None, 0.0)` when nothing is recognised."""
        ...
