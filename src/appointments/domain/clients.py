"""Client identity (BR-07): a phone in E.164 and/or an email."""

import re
from dataclasses import dataclass
from typing import Self

import phonenumbers

E164_PATTERN = re.compile(r"^\+[1-9][0-9]{1,14}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+$")


class InvalidClientContactError(ValueError):
    pass


@dataclass(frozen=True)
class ClientContact:
    phone_e164: str | None
    email: str | None

    @classmethod
    def create(cls, phone: str | None, email: str | None) -> Self:
        phone = (phone or "").strip() or None
        email = (email or "").strip() or None
        if phone is None and email is None:
            raise InvalidClientContactError("a client needs a phone or email")
        if phone is not None and not is_valid_e164(phone):
            raise InvalidClientContactError("phone must be a valid E.164 number")
        if email is not None and not EMAIL_PATTERN.match(email):
            raise InvalidClientContactError("email is malformed")
        return cls(phone_e164=phone, email=email)


def is_valid_e164(phone: str) -> bool:
    """Strict E.164 (`+` and digits only) and a number valid for its country."""
    if not E164_PATTERN.match(phone):
        return False
    try:
        parsed = phonenumbers.parse(phone, None)
    except phonenumbers.NumberParseException:
        return False
    return phonenumbers.is_valid_number(parsed)
