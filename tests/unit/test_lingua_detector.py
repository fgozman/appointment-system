"""T-P8-13: the lingua adapter of `LanguageDetector`."""

from appointments.adapters.lingua_detector import LinguaLanguageDetector


def test_T_P8_13_lingua_detects_romanian_and_english() -> None:
    detector = LinguaLanguageDetector()
    assert detector.detect("vreau o programare la cardiologie mâine")[0] == "ro"
    language, confidence = detector.detect("I would like to see a cardiologist tomorrow")
    assert language == "en"
    assert 0 < confidence <= 1
    assert detector.detect("") == (None, 0.0)
