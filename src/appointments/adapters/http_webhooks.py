"""Webhook sender over httpx: 10 s timeout, no redirects (a redirect is not delivery).

The URL comes from a company admin, so deliveries reach public addresses only (SSRF):
`PublicAddressTransport` resolves the host itself, refuses it when any address is not
global, and connects to the address it checked. A DNS answer that changes between the
check and the connection (rebinding) is never used; TLS still verifies the host name."""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Mapping

import httpx

from appointments.ports.webhooks import WebhookSendError

TIMEOUT = httpx.Timeout(10.0)
DEFAULT_PORTS = {"https": 443, "http": 80}

Resolve = Callable[[str, int], Awaitable[list[str]]]


class NonPublicAddressError(httpx.TransportError):
    """The webhook host resolves to a loopback, private, link-local or other non-global
    address; recorded like any connection failure (`network error`)."""


async def system_resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


class PublicAddressTransport(httpx.AsyncBaseTransport):
    def __init__(
        self, resolve: Resolve = system_resolve, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._resolve = resolve
        # No idle connections: the pool is keyed by address, and a connection verified for
        # one host name must not carry a request for another name on the same address.
        self._transport = transport or httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_keepalive_connections=0)
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.raw_host.decode("ascii")
        port = request.url.port or DEFAULT_PORTS[request.url.scheme]
        addresses = await self._resolve(host, port)
        if not addresses or not all(is_public(a) for a in addresses):
            raise NonPublicAddressError("webhook host is not a public address", request=request)
        # The Host header was set from the URL when the request was built and stays.
        request.url = request.url.copy_with(host=addresses[0])
        request.extensions = {**request.extensions, "sni_hostname": host}
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._transport.aclose()


def public_client() -> httpx.AsyncClient:
    """The worker's client for webhook deliveries; never shared with provider adapters."""
    return httpx.AsyncClient(transport=PublicAddressTransport())


class HttpWebhookSender:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> int:
        try:
            response = await self._http.post(
                url, content=body, headers=dict(headers), timeout=TIMEOUT, follow_redirects=False
            )
        except httpx.HTTPError as error:
            raise WebhookSendError(type(error).__name__) from None
        return response.status_code
