from typing import Protocol, runtime_checkable


@runtime_checkable
class RandomSource(Protocol):
    def token(self, n: int) -> str:
        """`n` random base62 characters."""
        ...

    def digits(self, n: int) -> str:
        """`n` random decimal digits."""
        ...

    def choice(self, alphabet: str, n: int) -> str:
        """`n` characters drawn uniformly from `alphabet`."""
        ...
