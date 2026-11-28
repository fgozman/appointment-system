"""Phase 10 deliverables: deployment guide (EU hosting), runbooks, environment variable
reference. The reference names every setting the app reads, every variable the compose
files, scripts and tests interpolate, so it cannot fall behind silently."""

import re
from pathlib import Path

from appointments.config import Settings

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = (ROOT / "docs" / "environment.md").read_text()


def _documented() -> set[str]:
    return set(re.findall(r"`([A-Z][A-Z0-9_]+)`", REFERENCE))


def test_P10_reference_documents_every_application_setting() -> None:
    settings = {name.upper() for name in Settings.model_fields}
    assert settings - _documented() == set()


def test_P10_reference_documents_every_compose_variable() -> None:
    used: set[str] = set()
    for path in [*ROOT.glob("deploy/compose/*.yml"), ROOT / "deploy/caddy/Caddyfile"]:
        used |= set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", path.read_text()))
        used |= set(re.findall(r"\{\$([A-Z][A-Z0-9_]*)", path.read_text()))
    assert used - _documented() == set()


def test_P10_reference_documents_script_and_test_variables() -> None:
    used: set[str] = set()
    for path in [*ROOT.glob("scripts/*.py"), *ROOT.glob("scripts/*.sh"),
                 *ROOT.glob("deploy/backup/*.sh"), *ROOT.glob("tests/deploy/*.py")]:  # fmt: skip
        text = path.read_text()
        used |= set(re.findall(r'environ(?:\.get)?\(\s*"([A-Z][A-Z0-9_]+)"', text))
        used |= set(re.findall(r'environ\["([A-Z][A-Z0-9_]+)"\]', text))
        used |= set(re.findall(r'env(?:\.get)?\(\s*"(SMOKE_[A-Z_]+)"', text))
        used |= set(re.findall(r'env\["(SMOKE_[A-Z_]+)"\]', text))
        used |= set(re.findall(r"\$\{([A-Z][A-Z0-9_]+):[-?=]", text))
    assert used - _documented() == set()


def test_P10_deliverables_exist_and_are_linked() -> None:
    guide = (ROOT / "docs" / "deployment-guide.md").read_text()
    for runbook in ("R-01", "R-03", "R-04", "R-06", "R-07"):
        assert runbook in guide
    assert "EU" in guide
    readme = (ROOT / "README.md").read_text()
    for doc in ("docs/deployment-guide.md", "docs/environment.md", "docs/runbooks/"):
        assert doc in readme
