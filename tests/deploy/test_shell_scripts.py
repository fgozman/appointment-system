"""Every deployment shell script passes shellcheck (scripts/, deploy/)."""

from pathlib import Path

import pytest

from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
SHELLCHECK_IMAGE = (
    "koalaman/shellcheck:v0.11.0"
    "@sha256:61862eba1fcf09a484ebcc6feea46f1782532571a34ed51fedf90dd25f925a8d"
)
SCRIPTS = sorted(
    str(p.relative_to(ROOT)) for p in [*ROOT.glob("scripts/*.sh"), *ROOT.glob("deploy/**/*.sh")]
)

pytestmark = [pytest.mark.docker, requires_docker]


def test_P10_shell_scripts_pass_shellcheck() -> None:
    assert "scripts/deploy.sh" in SCRIPTS
    docker(
        "run", "--rm", "--network", "none", "--volume", f"{ROOT}:/mnt:ro", "--workdir", "/mnt",
        SHELLCHECK_IMAGE, *SCRIPTS,
    )  # fmt: skip
