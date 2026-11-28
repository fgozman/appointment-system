"""T-D-02: Trivy reports no critical or high vulnerability with an available fix in the app
and Keycloak images (DEPLOYMENT.md 12, 16); the Caddy and backup images built for staging
and the ops VM are held to the same rule. Needs the vulnerability database: `network`.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.deploy.docker import docker, requires_docker
from tests.deploy.stack import IMAGES, build_images

TRIVY_IMAGE = (
    "aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb"
)

ROOT = Path(__file__).resolve().parents[2]
IGNORE_FILE = ROOT / "deploy" / "security" / "trivyignore.yaml"  # expiring exceptions

pytestmark = [pytest.mark.docker, pytest.mark.network, pytest.mark.slow, requires_docker]


@pytest.fixture(scope="module")
def images() -> dict[str, str]:
    return build_images()


@pytest.fixture(scope="module")
def cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("trivy-cache")


def scan(image: str, cache: Path) -> dict[str, Any]:
    output = docker(
        "run", "--rm",
        "--volume", "/var/run/docker.sock:/var/run/docker.sock:ro",
        "--volume", f"{cache}:/root/.cache/trivy",
        "--volume", f"{IGNORE_FILE}:/trivyignore.yaml:ro",
        TRIVY_IMAGE, "image", "--quiet", "--format", "json",
        "--scanners", "vuln", "--severity", "CRITICAL,HIGH", "--ignore-unfixed",
        "--ignorefile", "/trivyignore.yaml", image, timeout=1800,
    )  # fmt: skip
    report: dict[str, Any] = json.loads(output)
    return report


@pytest.mark.parametrize("variable", sorted(IMAGES))
def test_T_D_02_no_fixable_critical_or_high_vulnerabilities(
    variable: str, images: dict[str, str], cache: Path
) -> None:
    report = scan(images[variable], cache)
    findings = [
        f"{result['Target']}: {v['PkgName']} {v['InstalledVersion']} → {v['FixedVersion']} "
        f"({v['VulnerabilityID']}, {v['Severity']})"
        for result in report.get("Results", [])
        for v in result.get("Vulnerabilities") or []
    ]
    assert findings == []
