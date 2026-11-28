"""Through the staging edge (DEPLOYMENT.md 4, 10):

T-D-07: `auth` serves /realms/customers/.well-known/openid-configuration; /admin/ and
        /realms/master/ return 404; port 9000 and /metrics are not reachable from outside.
T-D-08: HTTP redirects to HTTPS; HSTS present; TLS 1.0/1.1 rejected.
"""

import socket
import ssl

import pytest

from tests.deploy.docker import requires_docker
from tests.deploy.staging import StagingTarget

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]

HSTS = "max-age=31536000; includeSubDomains"


# --- T-D-07 ---------------------------------------------------------------------------


def test_T_D_07_auth_serves_the_customers_discovery_document(staging: StagingTarget) -> None:
    response = staging.get("auth", "/realms/customers/.well-known/openid-configuration")
    assert response.status_code == 200
    body = response.json()
    assert body["issuer"] == f"{staging.auth_url}/realms/customers"
    assert body["jwks_uri"].startswith(f"{staging.auth_url}/realms/customers/")


@pytest.mark.parametrize(
    "path",
    [
        "/admin/",
        "/admin/master/console/",
        "/realms/master/",
        "/realms/master/.well-known/openid-configuration",
        "/realms/master/protocol/openid-connect/token",
        "/metrics",
        "/health/ready",
        "/",
    ],
)
def test_T_D_07_auth_paths_outside_realms_and_resources_are_404(
    staging: StagingTarget, path: str
) -> None:
    assert staging.get("auth", path).status_code == 404


@pytest.mark.parametrize("path", ["/metrics", "/metrics/x"])
def test_T_D_07_api_metrics_are_not_routed(staging: StagingTarget, path: str) -> None:
    assert staging.get("api", path).status_code == 404


@pytest.mark.parametrize("port", [9000, 8080, 8000, 9100, 5432])
def test_T_D_07_private_ports_are_not_reachable_from_outside(
    staging: StagingTarget, port: int
) -> None:
    host, _, _ = staging.edge_address("auth")
    with socket.socket() as sock:
        sock.settimeout(3)
        assert sock.connect_ex((host, port)) != 0, f"port {port} is reachable"


# --- T-D-08 ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["api", "auth"])
def test_T_D_08_http_redirects_to_https(staging: StagingTarget, host: str) -> None:
    response = staging.get(host, "/ready" if host == "api" else "/realms/customers", "http")
    assert response.status_code in (301, 308)
    assert response.headers["location"].startswith(f"https://{host}.")


@pytest.mark.parametrize(
    ("host", "path"),
    [
        ("api", "/health"),
        ("api", "/v1/does-not-exist"),
        ("auth", "/realms/customers/.well-known/openid-configuration"),
        ("auth", "/admin/"),
    ],
)
def test_T_D_08_hsts_on_every_response(staging: StagingTarget, host: str, path: str) -> None:
    assert staging.get(host, path).headers["strict-transport-security"] == HSTS


def _handshake(staging: StagingTarget, host: str, version: ssl.TLSVersion) -> str:
    address, port, name = staging.edge_address(host)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # only the protocol version is under test
    context.minimum_version = version
    context.maximum_version = version
    context.set_ciphers("ALL:@SECLEVEL=0")
    with socket.create_connection((address, port), timeout=5) as raw:
        try:
            with context.wrap_socket(raw, server_hostname=name) as tls:
                return str(tls.version())
        except ssl.SSLError as error:
            return f"refused:{error.reason}"


@pytest.mark.parametrize("version", [ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1])
@pytest.mark.parametrize("host", ["api", "auth"])
def test_T_D_08_tls_1_0_and_1_1_are_rejected(
    staging: StagingTarget, host: str, version: ssl.TLSVersion
) -> None:
    result = _handshake(staging, host, version)
    assert result.startswith("refused:")
    # The server refused (an alert), not our client library (which would never connect).
    assert "NO_PROTOCOLS_AVAILABLE" not in result


@pytest.mark.parametrize("version", [ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3])
def test_T_D_08_tls_1_2_and_1_3_are_accepted(
    staging: StagingTarget, version: ssl.TLSVersion
) -> None:
    assert (
        _handshake(staging, "api", version)
        == {
            ssl.TLSVersion.TLSv1_2: "TLSv1.2",
            ssl.TLSVersion.TLSv1_3: "TLSv1.3",
        }[version]
    )
