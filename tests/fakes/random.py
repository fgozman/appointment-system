import random
import string

BASE62 = string.digits + string.ascii_letters


class FakeRandomSource:
    """Seeded, reproducible randomness for tests."""

    def __init__(self, seed: int = 0) -> None:
        self._rng = random.Random(seed)  # noqa: S311 - deterministic by design

    def token(self, n: int) -> str:
        return "".join(self._rng.choice(BASE62) for _ in range(n))

    def digits(self, n: int) -> str:
        return "".join(self._rng.choice(string.digits) for _ in range(n))

    def choice(self, alphabet: str, n: int) -> str:
        return "".join(self._rng.choice(alphabet) for _ in range(n))
