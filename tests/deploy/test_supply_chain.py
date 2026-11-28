"""T-P10-03: `pip-audit` and `bandit` are clean. The "no secrets in the repository" half is
T-D-13 (`test_secrets.py`: gitleaks over the history, SOPS-only `deploy/secrets/`).

`bandit` reads only the source, so it runs in every test run. `pip-audit` asks the
vulnerability database (PyPI / OSV) about the locked versions and needs the network:
marked `network`, run by `nightly.yml` (decision for Phase 10, SPEC 15).
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BIN = Path(sys.executable).parent


def _tool(name: str) -> str:
    path = shutil.which(name, path=str(BIN))
    assert path is not None, f"{name} is not installed (uv sync)"
    return path


def test_T_P10_03_bandit_finds_nothing_in_src() -> None:
    result = subprocess.run(
        [_tool("bandit"), "-r", "src", "-c", "pyproject.toml", "-f", "json", "-q"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    report = json.loads(result.stdout)
    findings = [
        f"{r['filename']}:{r['line_number']} {r['test_id']} {r['issue_text']}"
        for r in report["results"]
    ]
    assert findings == []
    assert report["errors"] == []
    assert result.returncode == 0


@pytest.mark.network
def test_T_P10_03_pip_audit_finds_no_known_vulnerabilities(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--format",
            "requirements-txt",
            "--no-emit-project",
            "--all-groups",
            "--output-file",
            str(requirements),
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
        timeout=120,
    )
    result = subprocess.run(
        [
            _tool("pip-audit"),
            "--requirement",
            str(requirements),
            "--require-hashes",
            "--disable-pip",
            "--strict",
            "--progress-spinner",
            "off",
            "--format",
            "json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert result.stdout, result.stderr[-2000:]
    report = json.loads(result.stdout)
    vulnerable = [
        f"{d['name']} {d['version']}: {', '.join(v['id'] for v in d['vulns'])}"
        for d in report["dependencies"]
        if d.get("vulns")
    ]
    assert vulnerable == []
    assert result.returncode == 0, result.stderr[-2000:]
