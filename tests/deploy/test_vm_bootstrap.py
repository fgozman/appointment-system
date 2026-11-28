"""VM bootstrap and hardening (DEPLOYMENT.md 4, 16): `deploy/vm/bootstrap.sh <role>` opens
exactly the ports of section 4 per VM role, keeps SSH on the private interface, enables
automatic security updates and fail2ban."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (ROOT / "deploy" / "vm" / "bootstrap.sh").read_text()

# DEPLOYMENT.md 4: (port/protocol, source) per role.
EXPECTED = {
    # load balancer → api, keycloak; app VM ↔ app VM cluster; ops-vm scrapes metrics
    "app": {
        "8000/tcp private", "8080/tcp private", "7800/tcp private", "57800/tcp private",
        "9000/tcp private", "9100/tcp private", "9101/tcp private", "22/tcp private",
    },
    # WireGuard is the only public entry; traces and logs from app VMs; Grafana over VPN
    "ops": {
        "51820/udp public", "3000/tcp private", "3100/tcp private", "3001/tcp private",
        "9101/tcp private", "22/tcp private",
    },
    # one VM behind Caddy: 443 and 80 (redirect) public, WireGuard for admins
    "staging": {
        "80/tcp public", "443/tcp public", "51820/udp public", "3000/tcp private",
        "3100/tcp private", "3001/tcp private", "22/tcp private",
    },
}  # fmt: skip


def _ports(role: str) -> set[str]:
    match = re.search(rf"^\s*{role}\)\s*PORTS=\(([^)]*)\)", SCRIPT, re.MULTILINE)
    assert match, role
    return set(re.findall(r'"([^"]+)"', match.group(1)))


@pytest.mark.parametrize("role", sorted(EXPECTED))
def test_P10_firewall_opens_exactly_section_4(role: str) -> None:
    assert _ports(role) == EXPECTED[role]


def test_P10_hardening_baseline() -> None:
    assert SCRIPT.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in SCRIPT
    assert "ufw default deny incoming" in SCRIPT
    assert "unattended-upgrades" in SCRIPT
    assert "fail2ban" in SCRIPT
    assert "PasswordAuthentication no" in SCRIPT
    assert "ListenAddress $PRIVATE_IP" in SCRIPT
    assert "PermitRootLogin no" in SCRIPT
    assert "/var/lib/node_exporter/textfile" in SCRIPT
