import secrets
import string

BASE62 = string.digits + string.ascii_letters


class SystemRandomSource:
    """Cryptographically secure randomness for codes and keys."""

    def token(self, n: int) -> str:
        return "".join(secrets.choice(BASE62) for _ in range(n))

    def digits(self, n: int) -> str:
        return "".join(secrets.choice(string.digits) for _ in range(n))

    def choice(self, alphabet: str, n: int) -> str:
        return "".join(secrets.choice(alphabet) for _ in range(n))
