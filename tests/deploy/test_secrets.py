"""T-D-13: no plaintext secrets in the repository (DEPLOYMENT.md 6.3)."""

import shutil
import string
import subprocess
from pathlib import Path

import pytest

from tests.deploy.docker import requires_docker
from tests.deploy.sops import unencrypted_secret_files
from tests.fakes.random import FakeRandomSource

ROOT = Path(__file__).resolve().parents[2]
SECRETS_DIR = ROOT / "deploy" / "secrets"
GITLEAKS_IMAGE = (
    "zricethezav/gitleaks:v8.28.0"
    "@sha256:cdbb7c955abce02001a9f6c9f602fb195b7fadc1e812065883f695d1eeaba854"
)

ENCRYPTED = """\
database_url: ENC[AES256_GCM,data:q0vK1x==,iv:abc=,tag:def=,type:str]
twilio:
    auth_token: ENC[AES256_GCM,data:Zm9v,iv:abc=,tag:def=,type:str]
sops:
    age:
        - recipient: age1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq
    lastmodified: "2025-01-01T00:00:00Z"
    mac: ENC[AES256_GCM,data:bWFj,iv:abc=,tag:def=,type:str]
    version: 3.9.0
"""


def test_T_D_13_secrets_directory_exists_and_is_all_sops() -> None:
    assert SECRETS_DIR.is_dir()
    assert unencrypted_secret_files(SECRETS_DIR) == []


def test_T_D_13_sops_check_accepts_encrypted_file(tmp_path: Path) -> None:
    (tmp_path / "staging.sops.yaml").write_text(ENCRYPTED)
    assert unencrypted_secret_files(tmp_path) == []


@pytest.mark.parametrize(
    ("name", "content", "problem"),
    [
        ("staging.yaml", ENCRYPTED, "must be named"),
        (".env", "DATABASE_URL=postgres://u:p@h/db\n", "must be named"),
        ("staging.sops.yaml", "database_url: postgres://u:p@h/db\n", "no SOPS metadata"),
        (
            "staging.sops.yaml",
            ENCRYPTED.replace(
                "auth_token: ENC[AES256_GCM,data:Zm9v,iv:abc=,tag:def=,type:str]",
                "auth_token: plain-text-token",
            ),
            "staging.sops.yaml:3: value is not encrypted",
        ),
    ],
)
def test_T_D_13_sops_check_rejects_plaintext(
    tmp_path: Path, name: str, content: str, problem: str
) -> None:
    (tmp_path / name).write_text(content)
    problems = unencrypted_secret_files(tmp_path)
    assert problems
    assert problem in problems[0]


def _gitleaks(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--volume",
            f"{repo}:/repo:ro",
            GITLEAKS_IMAGE,
            "git",
            "/repo",
            "--config",
            "/repo/.gitleaks.toml",
            "--redact",
            "--no-banner",
            "--exit-code",
            "1",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.eu",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


@pytest.mark.docker
@pytest.mark.slow
@requires_docker
def test_T_D_13_gitleaks_finds_no_secrets_in_history() -> None:
    result = _gitleaks(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.docker
@pytest.mark.slow
@requires_docker
@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_T_D_13_gitleaks_detects_a_planted_secret(tmp_path: Path) -> None:
    """Guards against a scan that silently checks nothing."""
    _git(tmp_path, "init", "-q")
    shutil.copy(ROOT / ".gitleaks.toml", tmp_path / ".gitleaks.toml")
    # Built at run time so this source file holds no secret-shaped string.
    token = "ghp" + "_" + FakeRandomSource(seed=13).token(36)
    assert set(token[4:]) <= set(string.ascii_letters + string.digits)
    (tmp_path / "settings.py").write_text(f'GITHUB_TOKEN = "{token}"\n')
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "oops")
    result = _gitleaks(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert token not in result.stdout + result.stderr  # --redact
