"""Authentication and authorization failures, mapped to problem+json by the API layer."""

from typing import Literal

AuthenticationCode = Literal["unauthorized", "token_expired", "key_expired"]
AccessDeniedCode = Literal[
    "insufficient_scope",
    "user_token_required",
    "company_suspended",
    "no_company",
    "origin_not_allowed",
]


class AuthenticationFailed(Exception):
    """401: the credential is missing, invalid, expired or revoked."""

    def __init__(self, code: AuthenticationCode = "unauthorized") -> None:
        super().__init__(code)
        self.code: AuthenticationCode = code


class AccessDenied(Exception):
    """403: the caller is known but may not do this."""

    def __init__(self, code: AccessDeniedCode) -> None:
        super().__init__(code)
        self.code: AccessDeniedCode = code
