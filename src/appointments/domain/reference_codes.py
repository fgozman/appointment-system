"""Appointment reference codes like `APT-7K3Q9M` (SPEC 3, 11.2)."""

import re

from appointments.ports.random import RandomSource

# Digits 2-9 and capitals without I and O: nothing a client can misread.
REFERENCE_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
REFERENCE_CODE_LENGTH = 6
REFERENCE_CODE_PATTERN = re.compile(r"^APT-[2-9A-HJ-NP-Z]{6}$")


def generate_reference_code(random: RandomSource) -> str:
    return "APT-" + random.choice(REFERENCE_CODE_ALPHABET, REFERENCE_CODE_LENGTH)
