"""Recognise SOPS-encrypted YAML without decrypting it (T-D-13)."""

import re
from pathlib import Path

_ENCRYPTED = re.compile(r"^ENC\[[A-Z0-9_]+,data:.*\]$")
_LEAF = re.compile(r"^\s*(?:-\s+)?[^#:\s][^:]*:\s+(?P<value>\S.*)$")
_LIST_SCALAR = re.compile(r"^\s*-\s+(?P<value>[^:#]+)$")
EXEMPT = {".gitkeep", "README.md"}


def plaintext_problems(path: Path) -> list[str]:
    """Reasons why `path` is not a SOPS-encrypted YAML file; empty when it is."""
    if not path.name.endswith(".sops.yaml"):
        return [f"{path.name}: secrets files must be named *.sops.yaml"]
    text = path.read_text()
    data, sep, metadata = text.partition("\nsops:\n")
    if not sep or not re.search(r"^\s+mac:\s+ENC\[", metadata, re.MULTILINE):
        return [f"{path.name}: no SOPS metadata with a MAC"]
    problems = []
    for number, line in enumerate(data.splitlines(), start=1):
        match = _LEAF.match(line) or _LIST_SCALAR.match(line)
        if match and not _ENCRYPTED.match(match.group("value").strip().strip("'\"")):
            problems.append(f"{path.name}:{number}: value is not encrypted")
    return problems


def unencrypted_secret_files(directory: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        if path.name not in EXEMPT:
            problems.extend(plaintext_problems(path))
    return problems
