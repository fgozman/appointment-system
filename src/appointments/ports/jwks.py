from typing import Protocol, runtime_checkable

from jwt import PyJWK


@runtime_checkable
class JwksSource(Protocol):
    async def get_signing_key(self, kid: str) -> PyJWK | None:
        """The issuer's signing key with this `kid`, or None if it does not exist."""
        ...
