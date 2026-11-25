import pytest

from appointments.domain.clients import ClientContact, InvalidClientContactError


def test_T_P1_13_phone_or_email_required() -> None:
    with pytest.raises(InvalidClientContactError, match="phone or email"):
        ClientContact.create(phone=None, email=None)
    with pytest.raises(InvalidClientContactError, match="phone or email"):
        ClientContact.create(phone="  ", email="")


def test_T_P1_13_valid_e164_phone_accepted() -> None:
    contact = ClientContact.create(phone="+40722123456", email=None)
    assert contact == ClientContact(phone_e164="+40722123456", email=None)


def test_T_P1_13_email_only_accepted_and_trimmed() -> None:
    contact = ClientContact.create(phone=None, email="  Ana@Example.eu ")
    assert contact == ClientContact(phone_e164=None, email="Ana@Example.eu")


@pytest.mark.parametrize(
    "phone",
    [
        "0722123456",  # national format
        "+40 722 123 456",  # E.164 has no spaces
        "0040722123456",  # international prefix instead of +
        "+4072212",  # too short for Romania
        "+999123456789",  # no such country code
        "+40722123456x",
    ],
)
def test_T_P1_13_phone_must_be_valid_e164(phone: str) -> None:
    with pytest.raises(InvalidClientContactError, match=r"E\.164"):
        ClientContact.create(phone=phone, email=None)


@pytest.mark.parametrize("email", ["ana", "ana@", "@example.eu", "a b@example.eu", "a@b@c"])
def test_T_P1_13_malformed_email_rejected(email: str) -> None:
    with pytest.raises(InvalidClientContactError, match="email"):
        ClientContact.create(phone="+40722123456", email=email)
