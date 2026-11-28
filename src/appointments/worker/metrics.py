"""The worker's `/metrics` (DEPLOYMENT.md 3.2: port 9100, private; the container
healthcheck calls it). Plain Prometheus text, served without extra dependencies: rows and
failures per job, then the process registry (notification sends, dead letters, due lag)."""

import asyncio
from typing import Protocol

from appointments.observability.metrics import REGISTRY


class Counted(Protocol):
    totals: dict[str, int]
    failures: dict[str, int]


def render(worker: Counted) -> str:
    lines = [
        "# TYPE appointments_worker_up gauge",
        "appointments_worker_up 1",
        "# TYPE appointments_worker_rows_total counter",
        *(
            f'appointments_worker_rows_total{{job="{j}"}} {n}'
            for j, n in sorted(worker.totals.items())
        ),
        "# TYPE appointments_worker_failures_total counter",
        *(
            f'appointments_worker_failures_total{{job="{j}"}} {n}'
            for j, n in sorted(worker.failures.items())
        ),
    ]
    return "\n".join(lines) + "\n" + REGISTRY.render()


class MetricsServer:
    def __init__(self, worker: Counted, host: str = "0.0.0.0", port: int = 9100) -> None:  # noqa: S104  # nosec B104 - private network, never published
        self._worker = worker
        self._host = host
        self._port = port
        self._server: asyncio.Server | None = None

    async def start(self) -> int:
        """Returns the bound port (an ephemeral one for port 0)."""
        self._server = await asyncio.start_server(self._handle, self._host, self._port)
        port: int = self._server.sockets[0].getsockname()[1]
        return port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=5)
            path = request_line.decode(errors="replace").split(" ")[1:2]
            if path == ["/metrics"]:
                body = render(self._worker).encode()
                head = "HTTP/1.1 200 OK\r\nContent-Type: text/plain; version=0.0.4\r\n"
            else:
                body = b"not found\n"
                head = "HTTP/1.1 404 Not Found\r\nContent-Type: text/plain\r\n"
            writer.write(f"{head}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode())
            writer.write(body)
            await writer.drain()
        except (TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()
