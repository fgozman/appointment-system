"""`LanguageDetector` with lingua (all languages, low-accuracy mode: fast, small memory)."""

from functools import cached_property

from lingua import LanguageDetector as Lingua
from lingua import LanguageDetectorBuilder


class LinguaLanguageDetector:
    @cached_property
    def _detector(self) -> Lingua:
        return LanguageDetectorBuilder.from_all_languages().with_low_accuracy_mode().build()

    def detect(self, text: str) -> tuple[str | None, float]:
        values = self._detector.compute_language_confidence_values(text)
        if not values or values[0].value <= 0:
            return None, 0.0
        return values[0].language.iso_code_639_1.name.lower(), float(values[0].value)
