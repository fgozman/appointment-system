"""Company lifecycle rules (BR-20)."""

from typing import Literal

CompanyStatus = Literal["active", "suspended"]


def may_send_messages(status: str) -> bool:
    """A suspended company's jobs send no messages (BR-20); its data is kept."""
    return status == "active"
