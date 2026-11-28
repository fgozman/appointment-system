"""T-D-02 exceptions (DEPLOYMENT.md 12, 16): only findings upstream has not fixed yet, each
with a reason, a narrow path and an expiry at most 90 days after it was added; Trivy drops
an expired entry by itself, so T-D-02 fails again on that date."""

from datetime import date
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
IGNORE_FILE = ROOT / "deploy" / "security" / "trivyignore.yaml"
MAX_DAYS = 90


def _entries() -> list[dict[str, Any]]:
    document = yaml.safe_load(IGNORE_FILE.read_text()) or {}
    assert set(document) <= {"vulnerabilities"}
    entries: list[dict[str, Any]] = document.get("vulnerabilities") or []
    return entries


def test_T_D_02_every_exception_is_justified_scoped_and_expiring() -> None:
    for entry in _entries():
        assert entry["id"].startswith(("CVE-", "GHSA-")), entry
        assert len(entry["statement"]) > 40, entry["id"]
        assert entry["paths"], entry["id"]
        assert all("*" not in path for path in entry["paths"]), entry["id"]
        added = date.fromisoformat(entry["statement"].split("added ", 1)[1][:10])
        expires = date.fromisoformat(str(entry["expired_at"]))
        assert 0 < (expires - added).days <= MAX_DAYS, entry["id"]


def test_T_D_02_the_scan_uses_the_exception_file() -> None:
    scan = (ROOT / "tests" / "deploy" / "test_image_vulnerabilities.py").read_text()
    assert "--ignorefile" in scan
    assert "deploy/security/trivyignore.yaml" in scan or "IGNORE_FILE" in scan
