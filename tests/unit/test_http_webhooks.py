"""Webhook sender (SPEC 10.2 Outgoing webhooks): deliveries reach public addresses only.
A company admin chooses the URL, so the worker must not post into the private network
(SSRF). The transport resolves the host itself and connects to the address it checked, so
a DNS answer that changes between check and connect cannot get around it."""

from collections.abc import Awaitable, Callable

import httpx
import pytest
import respx

from appointments.adapters.http_webhooks import HttpWebhookSender, PublicAddressTransport
from appointments.ports.webhooks import WebhookSendError

PUBLIC = "93.184.216.34"
URL = "https://hooks.clinic.eu/appointments"


def resolver(*addresses: str) -> Callable[[str, int], Awaitable[list[str]]]:
    async def resolve(host: str, port: int) -> list[str]:
        assert (host, port) == ("hooks.clinic.eu", 443)
        return list(addresses)

    return resolve


async def _post(*addresses: str) -> int:
    transport = PublicAddressTransport(resolve=resolver(*addresses))
    async with httpx.AsyncClient(transport=transport) as http:
        return await HttpWebhookSender(http).post(URL, b"{}", {"X-Webhook-Id": "1"})


async def test_P5_webhook_posts_to_the_checked_address_with_the_original_host() -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(f"https://{PUBLIC}/appointments").respond(204)
        assert await _post(PUBLIC) == 204
    sent = route.calls.last.request
    assert sent.headers["host"] == "hooks.clinic.eu"  # TLS and virtual hosting use the name
    assert sent.extensions["sni_hostname"] == "hooks.clinic.eu"


@pytest.mark.parametrize(
    "addresses",
    [
        ("127.0.0.1",),
        ("10.0.0.5",),
        ("172.16.0.1",),
        ("192.168.1.10",),
        ("169.254.169.254",),  # cloud metadata
        ("100.64.0.1",),  # carrier-grade NAT
        ("0.0.0.0",),  # noqa: S104 - an address the transport must refuse
        ("::1",),
        ("fc00::1",),
        ("fe80::1",),
        ("::ffff:10.0.0.5",),  # IPv4-mapped private address
        ("224.0.0.1",),
        (PUBLIC, "10.0.0.5"),  # any private answer refuses the host
        (),
    ],
)
async def test_P5_webhook_to_a_non_public_address_is_a_network_error(
    addresses: tuple[str, ...],
) -> None:
    with respx.mock(assert_all_mocked=True) as mock:
        with pytest.raises(WebhookSendError):
            await _post(*addresses)
        assert mock.calls.call_count == 0


async def test_P5_webhook_to_a_literal_private_address_is_refused_without_dns() -> None:
    transport = PublicAddressTransport()  # the system resolver returns a literal unchanged
    async with httpx.AsyncClient(transport=transport) as http:
        with respx.mock(assert_all_mocked=True) as mock:
            with pytest.raises(WebhookSendError):
                await HttpWebhookSender(http).post("https://10.0.0.5:8443/", b"{}", {})
            assert mock.calls.call_count == 0
