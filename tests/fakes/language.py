class FakeLanguageDetector:
    """Table-driven: known texts get their (language, confidence); others (None, 0.0)."""

    def __init__(self, table: dict[str, tuple[str, float]] | None = None) -> None:
        self.table = dict(table or {})
        self.calls: list[str] = []

    def detect(self, text: str) -> tuple[str | None, float]:
        self.calls.append(text)
        return self.table.get(text, (None, 0.0))
